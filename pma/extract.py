"""Extract raw Kalshi data (markets, trades, 1-minute candles) for one sport and time window.

Everything returned here is Kalshi's raw JSON (as dicts); cleaning happens in transform.py.
Kalshi moves older data to /historical endpoints, so each fetch asks both the historical and
the live endpoint and merges the results.

Run one sport and week and save the raw JSON locally:
    uv run python -m pma.extract --sport NBA --week 2026-11-30
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import logging
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pma import config
from pma.kalshi import KalshiClient, parse_ts, to_unix

MAX_CANDLES_PER_REQUEST = 4900  # Kalshi caps a candlestick request at 5,000 periods

log = logging.getLogger(__name__)


# ---------- markets ----------

def list_markets(client: KalshiClient, series: str) -> list[dict]:
    """Every market in a series, from both the historical and live endpoints (live wins)."""
    by_ticker: dict[str, dict] = {}
    for path in ("/historical/markets", "/markets"):
        for m in client.paginate(path, "markets", {"series_ticker": series}):
            by_ticker[m["ticker"]] = m
    return list(by_ticker.values())


def market_end(m: dict) -> dt.datetime:
    """Latest time the market could have traded: its close time, or settlement if later."""
    end = parse_ts(m["close_time"])
    if m.get("settlement_ts"):
        end = max(end, parse_ts(m["settlement_ts"]))
    return end


def markets_in_window(markets: Iterable[dict], start: dt.datetime, end: dt.datetime) -> list[dict]:
    """Markets open at any point in [start, end)."""
    out = []
    for m in markets:
        if not m.get("open_time") or not m.get("close_time"):
            continue
        if parse_ts(m["open_time"]) < end and market_end(m) >= start:
            out.append(m)
    return sorted(out, key=lambda m: m["ticker"])


# ---------- trades ----------

def fetch_trades(client: KalshiClient, ticker: str, start: dt.datetime, end: dt.datetime) -> list[dict]:
    """All trades in one market with start <= created_time < end, de-duplicated on trade_id."""
    params = {"ticker": ticker, "min_ts": to_unix(start), "max_ts": to_unix(end) + 1}
    by_id: dict[str, dict] = {}
    for path in ("/historical/trades", "/markets/trades"):
        for t in client.paginate(path, "trades", params):
            by_id[t["trade_id"]] = t
    rows = [t for t in by_id.values() if start <= parse_ts(t["created_time"]) < end]
    return sorted(rows, key=lambda t: (t["created_time"], t["trade_id"]))


# ---------- candles ----------

def _candle_paths(series: str, m: dict, settled_cutoff: dt.datetime | None) -> list[str]:
    t = m["ticker"]
    hist = f"/historical/markets/{t}/candlesticks"
    live = f"/series/{series}/markets/{t}/candlesticks"
    archived = (
        settled_cutoff is not None
        and m.get("settlement_ts")
        and parse_ts(m["settlement_ts"]) < settled_cutoff
    )
    return [hist, live] if archived else [live, hist]


def _fetch_range(client: KalshiClient, path: str, start_s: int, end_s: int, interval_min: int):
    """Candles in [start_s, end_s], chunked under Kalshi's per-request cap. None if a 404."""
    rows, step = [], MAX_CANDLES_PER_REQUEST * 60 * interval_min
    s = start_s
    while s < end_s:
        e = min(end_s, s + step)
        body = client.get(
            path, {"start_ts": s, "end_ts": e, "period_interval": interval_min}, allow_404=True
        )
        if body is None:
            return None
        rows += body.get("candlesticks") or []
        s = e
    return rows


def fetch_candles(
    client: KalshiClient,
    series: str,
    m: dict,
    start: dt.datetime,
    end: dt.datetime,
    settled_cutoff: dt.datetime | None = None,
    interval_min: int = 1,
) -> list[dict]:
    """1-minute candles for one market whose period ends in (start, end], de-duplicated.

    Tries the endpoint where the market most likely lives, then the other one if that is empty.
    Each candle gets a `ticker` field added so rows stay identifiable after merging.
    """
    lo = max(start, parse_ts(m["open_time"]))
    hi = min(end, market_end(m), dt.datetime.now(dt.UTC))
    if lo >= hi:
        return []
    start_s = to_unix(lo) // 60 * 60
    end_s = -(-to_unix(hi) // 60) * 60  # round up to the minute
    rows = None
    for path in _candle_paths(series, m, settled_cutoff):
        rows = _fetch_range(client, path, start_s, end_s, interval_min)
        if rows:
            break
    lo_s, hi_s = to_unix(start), to_unix(end)
    by_ts = {c["end_period_ts"]: c for c in rows or [] if lo_s < c["end_period_ts"] <= hi_s}
    return [dict(by_ts[k], ticker=m["ticker"]) for k in sorted(by_ts)]


# ---------- one sport, one window ----------

def extract(
    client: KalshiClient,
    sport: config.Sport,
    start: dt.datetime,
    end: dt.datetime,
    workers: int = 4,
    all_markets: list[dict] | None = None,
    cutoff: dt.datetime | None = None,
) -> dict[str, list[dict]]:
    """Raw markets, trades and candles for one sport in [start, end).

    A backfill passes `all_markets` and `cutoff` once per sport, so they aren't re-fetched
    for every week."""
    if all_markets is None:
        all_markets = list_markets(client, sport.series)
    if cutoff is None:
        cutoff = client.historical_cutoff().get("market_settled_ts")
    markets = markets_in_window(all_markets, start, end)
    log.info("%s: %d markets open in the window", sport.name, len(markets))

    with ThreadPoolExecutor(workers) as pool:
        trades = pool.map(lambda m: fetch_trades(client, m["ticker"], start, end), markets)
        candles = pool.map(
            lambda m: fetch_candles(client, sport.series, m, start, end, cutoff), markets
        )
        return {
            "markets": markets,
            "trades": [t for ts in trades for t in ts],
            "candles": [c for cs in candles for c in cs],
        }


# ---------- command line ----------

def week_bounds(monday: dt.date) -> tuple[dt.datetime, dt.datetime]:
    if monday.weekday() != 0:
        raise ValueError(f"{monday} is not a Monday")
    start = dt.datetime.combine(monday, dt.time(), dt.UTC)
    return start, start + dt.timedelta(days=7)


def save_jsonl_gz(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wt") as f:
        for r in rows:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Extract one week of raw Kalshi data for a sport.")
    ap.add_argument("--sport", required=True, help="a sport name from config/sports.yaml")
    ap.add_argument("--week", required=True, type=dt.date.fromisoformat, help="the Monday, YYYY-MM-DD")
    ap.add_argument("--out", default="data/raw", type=Path)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    sport = config.load().sports[a.sport]
    start, end = week_bounds(a.week)
    t0 = time.monotonic()
    raw = extract(KalshiClient(), sport, start, end, a.workers)
    folder = a.out / sport.name / a.week.isoformat()
    for table, rows in raw.items():
        save_jsonl_gz(rows, folder / f"{table}.jsonl.gz")
    log.info(
        "%s week of %s: %d markets, %d trades, %d candles -> %s (%.0fs)",
        sport.name, a.week, len(raw["markets"]), len(raw["trades"]), len(raw["candles"]),
        folder, time.monotonic() - t0,
    )


if __name__ == "__main__":
    main()
