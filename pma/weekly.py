"""The weekly ETL job: extract one week from Kalshi, clean it, write Parquet, upload to S3.

    uv run python -m pma.weekly                      # last complete week, every in-season sport
    uv run python -m pma.weekly --week 2026-11-30 --sports NBA --from-raw --no-upload

A week runs Monday 00:00 to the next Monday 00:00, UTC. Trades are filed by their own
timestamp; a 1-minute candle is filed by the minute it covers (its end time minus one minute).
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import logging
import sys
import time
from pathlib import Path

import pandas as pd

from pma import config, extract, load, transform
from pma.kalshi import KalshiClient

log = logging.getLogger("pma")

TABLES = {
    "trades": (transform.clean_trades, transform.TRADES_SCHEMA),
    "candles": (transform.clean_candles, transform.CANDLES_SCHEMA),
    "markets": (transform.clean_markets, transform.MARKETS_SCHEMA),
}


def last_complete_week(today: dt.date) -> dt.date:
    """Monday of the most recent Monday-Sunday week that has fully ended."""
    return today - dt.timedelta(days=today.weekday() + 7)


def check_window(table: str, df: pd.DataFrame, start: dt.datetime, end: dt.datetime) -> None:
    """Fail loudly if a row falls outside its week: that would mean a bug upstream."""
    if df.empty or table == "markets":
        return
    ts = df["ts"]
    ok = ts.between(start, end, inclusive="left" if table == "trades" else "right")
    if not ok.all():
        raise ValueError(f"{table}: {int((~ok).sum())} rows outside the week {start:%Y-%m-%d}")


def read_raw(folder: Path) -> dict[str, list[dict]] | None:
    paths = {t: folder / f"{t}.jsonl.gz" for t in TABLES}
    if not all(p.exists() for p in paths.values()):
        return None
    out = {}
    for t, p in paths.items():
        with gzip.open(p, "rt") as f:
            out[t] = [json.loads(line) for line in f]
    return out


def run_sport(
    sport: config.Sport,
    week: dt.date,
    *,
    client: KalshiClient,
    raw_dir: Path,
    clean_dir: Path,
    from_raw: bool,
    upload: bool,
    s3=None,
    all_markets: list[dict] | None = None,
    cutoff: dict[str, dt.datetime] | None = None,
) -> dict:
    start, end = extract.week_bounds(week)
    raw_folder = raw_dir / sport.name / week.isoformat()
    raw = read_raw(raw_folder) if from_raw else None
    if raw is None:
        raw = extract.extract(client, sport, start, end, all_markets=all_markets, cutoff=cutoff)
        for t, rows in raw.items():
            extract.save_jsonl_gz(rows, raw_folder / f"{t}.jsonl.gz")
    else:
        log.info("%s: using saved raw data in %s", sport.name, raw_folder)

    summary = {"sport": sport.name, "week": week.isoformat(), "tables": {}}
    for table, (clean, schema) in TABLES.items():
        df, rep = clean(raw[table])
        check_window(table, df, start, end)
        info = {"rows": rep.rows_out, "dropped": rep.dropped}
        if rep.rows_out:
            key = load.s3_key(config.s3_prefix(), sport.name, table, week)
            path = load.write_parquet(transform.to_arrow(df, schema), clean_dir / key)
            info["parquet_bytes"] = path.stat().st_size
            if upload:
                info["s3"] = load.upload(path, config.bucket(), key, s3)
        summary["tables"][table] = info
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--week", type=dt.date.fromisoformat, help="Monday of the week (default: last complete week)")
    ap.add_argument("--sports", nargs="*", help="sport names (default: every sport in season that week)")
    ap.add_argument("--raw-dir", type=Path, default=Path("data/raw"))
    ap.add_argument("--clean-dir", type=Path, default=Path("data/clean"))
    ap.add_argument("--from-raw", action="store_true", help="reuse saved raw JSON instead of calling the API")
    ap.add_argument("--no-upload", action="store_true", help="write Parquet locally only")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    config.load_dotenv()

    cfg = config.load()
    week = a.week or last_complete_week(dt.datetime.now(dt.UTC).date())
    if week.weekday() != 0:
        ap.error(f"--week {week} is not a Monday")
    sunday = week + dt.timedelta(days=6)
    if a.sports:
        unknown = set(a.sports) - set(cfg.sports)
        if unknown:
            ap.error(f"unknown sports: {sorted(unknown)}")
        sports = [cfg.sports[s] for s in a.sports]
    else:
        sports = [s for s in cfg.sports.values() if s.in_season(week) or s.in_season(sunday)]
    if not a.no_upload:
        config.bucket()  # fail before any work if the bucket isn't set

    client, t0, failed = KalshiClient(), time.monotonic(), []
    for sport in sports:
        try:
            s = run_sport(
                sport, week, client=client, raw_dir=a.raw_dir, clean_dir=a.clean_dir,
                from_raw=a.from_raw, upload=not a.no_upload,
            )
        except Exception:
            log.exception("%s failed", sport.name)
            failed.append(sport.name)
            continue
        parts = []
        for table, info in s["tables"].items():
            dropped = sum(info["dropped"].values())
            parts.append(f"{info['rows']:,} {table}" + (f" ({dropped:,} dropped)" if dropped else ""))
        log.info("%s %s: %s", sport.name, week, ", ".join(parts))

    where = "local only" if a.no_upload else "with S3 upload"
    log.info(
        "week %s: %d/%d sports done, %s, %.0fs%s",
        week, len(sports) - len(failed), len(sports), where, time.monotonic() - t0,
        f"; FAILED: {', '.join(failed)}" if failed else "",
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
