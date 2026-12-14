"""Extract raw Kalshi data (markets, trades, 1-minute candles) for one sport and time window.

Everything returned here is Kalshi's raw JSON (as dicts); cleaning happens in transform.py.
Kalshi moves older data to /historical endpoints, at a cutoff that advances about a day each day.
A week that ended before the trade cutoff is read from /historical only, a week that starts well
after it from the live endpoint only, and a week near the cutoff from both, merged.

Run one sport and week and save the raw JSON locally:
    uv run python -m pma.extract --sport NBA --week 2026-11-30
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import logging
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pma import config
from pma.kalshi import KalshiClient, parse_ts, to_unix

MAX_CANDLES_PER_REQUEST = 4900  # Kalshi caps a candlestick request at 5,000 periods
# The cutoff can move forward while a week is being pulled, so a week is read from the live
# endpoint only when it starts at least this long after the cutoff.
LIVE_ONLY_MARGIN = dt.timedelta(days=1)
PROGRESS_EVERY = 120.0  # seconds between progress lines while a week is being pulled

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

def trade_paths(start: dt.datetime, end: dt.datetime, trades_cutoff: dt.datetime | None) -> list[str]:
    """The trade endpoints that can hold trades in [start, end).

    Trades created before the cutoff are all in /historical (checked against the live endpoint
    on 2026-12-14: it had none that /historical lacked), and newer ones only in the live one."""
    if trades_cutoff is not None:
        if end <= trades_cutoff:
            return ["/historical/trades"]
        if start >= trades_cutoff + LIVE_ONLY_MARGIN:
            return ["/markets/trades"]
    return ["/historical/trades", "/markets/trades"]


def fetch_trades(
    client: KalshiClient,
    ticker: str,
    start: dt.datetime,
    end: dt.datetime,
    trades_cutoff: dt.datetime | None = None,
) -> list[dict]:
    """All trades in one market with start <= created_time < end, de-duplicated on trade_id."""
    params = {"ticker": ticker, "min_ts": to_unix(start), "max_ts": to_unix(end) + 1}
    by_id: dict[str, dict] = {}
    for path in trade_paths(start, end, trades_cutoff):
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

class Progress:
    """Logs how far a week has got, at most once every `every` seconds, from any thread."""

    def __init__(self, label: str, markets: int, every: float = PROGRESS_EVERY, clock=time.monotonic):
        self.label, self.markets, self.every, self._clock = label, markets, every, clock
        self._lock = threading.Lock()
        self._t0 = self._last = clock()
        self.done = {"trades": 0, "candles": 0}
        self.rows = {"trades": 0, "candles": 0}

    def add(self, kind: str, rows: int) -> None:
        with self._lock:
            self.done[kind] += 1
            self.rows[kind] += rows
            now = self._clock()
            if now - self._last < self.every:
                return
            self._last = now
            log.info(
                "%s: trades %d/%d markets (%s rows), candles %d/%d markets (%s rows), %.0fs",
                self.label, self.done["trades"], self.markets, f"{self.rows['trades']:,}",
                self.done["candles"], self.markets, f"{self.rows['candles']:,}", now - self._t0,
            )


def extract(
    client: KalshiClient,
    sport: config.Sport,
    start: dt.datetime,
    end: dt.datetime,
    workers: int = 4,
    all_markets: list[dict] | None = None,
    cutoff: dict[str, dt.datetime] | None = None,
) -> dict[str, list[dict]]:
    """Raw markets, trades and candles for one sport in [start, end).

    `cutoff` is `client.historical_cutoff()`. A backfill passes `all_markets` once per sport,
    so the market list isn't re-fetched for every week."""
    if all_markets is None:
        all_markets = list_markets(client, sport.series)
    if cutoff is None:
        cutoff = client.historical_cutoff()
    settled_cutoff, trades_cutoff = cutoff.get("market_settled_ts"), cutoff.get("trades_created_ts")
    markets = markets_in_window(all_markets, start, end)
    label = f"{sport.name} {start:%Y-%m-%d}"
    log.info("%s: %d markets open in the window", label, len(markets))
    progress = Progress(label, len(markets))

    def trades_of(m: dict) -> list[dict]:
        rows = fetch_trades(client, m["ticker"], start, end, trades_cutoff)
        progress.add("trades", len(rows))
        return rows

    def candles_of(m: dict) -> list[dict]:
        rows = fetch_candles(client, sport.series, m, start, end, settled_cutoff)
        progress.add("candles", len(rows))
        return rows

    with ThreadPoolExecutor(workers) as pool:
        trades = pool.map(trades_of, markets)
        candles = pool.map(candles_of, markets)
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
