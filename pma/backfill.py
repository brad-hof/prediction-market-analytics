"""Rebuild the full history from the Kalshi API, one sport and one week at a time.

Two steps, so a long download never depends on an AWS sign-in that can expire mid-run:

    uv run python -m pma.backfill pull --sports NBA      # API -> clean Parquet on this machine
    uv run python -m pma.backfill upload                 # local Parquet -> S3 (skips files already there)

`pull` saves a marker after each finished week, so stopping and re-running picks up where it
left off. Each week's raw JSON is deleted once that week is cleaned, unless --keep-raw is given.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

from pma import config, extract, load, weekly
from pma.kalshi import KalshiClient, parse_ts

log = logging.getLogger("pma")


def monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def weeks_between(first: dt.date, last: dt.date) -> list[dt.date]:
    """Mondays from the week containing `first` to the week containing `last`, inclusive."""
    out, w = [], monday(first)
    while w <= monday(last):
        out.append(w)
        w += dt.timedelta(days=7)
    return out


def first_market_week(markets: list[dict], floor: dt.date) -> dt.date:
    opens = [parse_ts(m["open_time"]).date() for m in markets if m.get("open_time")]
    return max(min(opens), floor) if opens else floor


# ---------- pull ----------

def pull_sport(
    sport: config.Sport,
    *,
    client: KalshiClient,
    start: dt.date,
    last_week: dt.date,
    raw_dir: Path,
    clean_dir: Path,
    state_dir: Path,
    keep_raw: bool,
) -> dict:
    t0 = time.monotonic()
    all_markets = extract.list_markets(client, sport.series)
    cutoff = client.historical_cutoff().get("market_settled_ts")
    weeks = weeks_between(first_market_week(all_markets, start), last_week)
    done_dir = state_dir / sport.name
    todo = [w for w in weeks if not (done_dir / f"{w}.json").exists()]
    log.info(
        "%s: %d markets; weeks %s to %s (%d total, %d already done)",
        sport.name, len(all_markets), weeks[0] if weeks else "-", last_week,
        len(weeks), len(weeks) - len(todo),
    )

    totals = {"trades": 0, "candles": 0, "markets": 0}
    for i, week in enumerate(todo, 1):
        tw, retries0 = time.monotonic(), client.retries
        summary = weekly.run_sport(
            sport, week, client=client, raw_dir=raw_dir, clean_dir=clean_dir,
            from_raw=True, upload=False, all_markets=all_markets, cutoff=cutoff,
        )
        done_dir.mkdir(parents=True, exist_ok=True)
        (done_dir / f"{week}.json").write_text(json.dumps(summary, indent=1))
        if not keep_raw:
            shutil.rmtree(raw_dir / sport.name / week.isoformat(), ignore_errors=True)
        rows = {t: info["rows"] for t, info in summary["tables"].items()}
        for t, n in rows.items():
            totals[t] += n
        elapsed = time.monotonic() - t0
        eta = elapsed / i * (len(todo) - i)
        log.info(
            "%s %s [%d/%d]: %s trades, %s candles (%.0fs, %d retries; about %.1f h left)",
            sport.name, week, i, len(todo), f"{rows['trades']:,}", f"{rows['candles']:,}",
            time.monotonic() - tw, client.retries - retries0, eta / 3600,
        )
    return {"sport": sport.name, "weeks": len(todo), **totals, "seconds": time.monotonic() - t0}


def cmd_pull(a, cfg: config.Config) -> int:
    sports = [cfg.sports[s] for s in a.sports] if a.sports else list(cfg.sports.values())
    last_week = a.to or weekly.last_complete_week(dt.datetime.now(dt.UTC).date())
    client, failed = KalshiClient(), []
    for sport in sports:
        try:
            s = pull_sport(
                sport, client=client, start=a.start or cfg.backfill_start, last_week=last_week,
                raw_dir=a.raw_dir, clean_dir=a.clean_dir, state_dir=a.state_dir, keep_raw=a.keep_raw,
            )
        except Exception:
            log.exception("%s stopped; re-run the same command to resume", sport.name)
            failed.append(sport.name)
            continue
        log.info(
            "%s done: %d new weeks, %s trades, %s candles in %.1f h",
            s["sport"], s["weeks"], f"{s['trades']:,}", f"{s['candles']:,}", s["seconds"] / 3600,
        )
    if failed:
        log.error("not finished: %s", ", ".join(failed))
    return 1 if failed else 0


# ---------- upload ----------

def remote_checksum(s3, bucket: str, key: str) -> str | None:
    try:
        head = s3.head_object(Bucket=bucket, Key=key, ChecksumMode="ENABLED")
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return None
        raise
    return head.get("ChecksumSHA256")


def cmd_upload(a, cfg: config.Config) -> int:
    bucket, prefix = config.bucket(), config.s3_prefix()
    root = a.clean_dir / prefix
    files = sorted(root.rglob("part-0.parquet"))
    if a.sports:
        files = [f for f in files if any(f"sport={s}/" in f.as_posix() for s in a.sports)]
    s3 = boto3.client("s3")
    log.info("checking %d local files against s3://%s/%s/", len(files), bucket, prefix)

    def one(path: Path) -> str:
        key = path.relative_to(a.clean_dir).as_posix()
        if remote_checksum(s3, bucket, key) == load.sha256_b64(path):
            return "same"
        load.upload(path, bucket, key, s3)
        return "uploaded"

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(one, files))
    n_up = results.count("uploaded")
    log.info("%d uploaded, %d already in S3 and identical", n_up, results.count("same"))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pull", "upload"):
        p = sub.add_parser(name)
        p.add_argument("--sports", nargs="*", help="sport names (default: all)")
        p.add_argument("--clean-dir", type=Path, default=Path("data/clean"))
    pull = sub.choices["pull"]
    pull.add_argument("--start", type=dt.date.fromisoformat, help="default: backfill_start in sports.yaml")
    pull.add_argument("--to", type=dt.date.fromisoformat, help="Monday of the last week (default: last complete week)")
    pull.add_argument("--raw-dir", type=Path, default=Path("data/raw"))
    pull.add_argument("--state-dir", type=Path, default=Path("data/backfill"))
    pull.add_argument("--keep-raw", action="store_true", help="keep each week's raw JSON after cleaning")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    # one line per week is enough: retries are counted in that line instead of logged one by one
    logging.getLogger("pma.extract").setLevel(logging.WARNING)
    logging.getLogger("pma.kalshi").setLevel(logging.ERROR)
    config.load_dotenv()
    cfg = config.load()
    unknown = set(a.sports or []) - set(cfg.sports)
    if unknown:
        ap.error(f"unknown sports: {sorted(unknown)}")
    if a.cmd == "pull" and a.to and a.to.weekday() != 0:
        ap.error(f"--to {a.to} is not a Monday")
    return cmd_pull(a, cfg) if a.cmd == "pull" else cmd_upload(a, cfg)


if __name__ == "__main__":
    sys.exit(main())
