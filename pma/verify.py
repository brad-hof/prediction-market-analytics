"""Check the backfill against an earlier, independent pull of the same Kalshi trades.

For each market (ticker), compare the number of trades and the total contracts in both sources,
over the time range the reference covers. Markets that match exactly are the evidence the
pipeline is right; every mismatch is listed so it can be explained.

    uv run python -m pma.verify --sports NBA

Reference file locations come from config/verify_sources.local.yaml (git-ignored; see the
.example file). Reference files are only read.
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import sys
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import yaml

from pma import config

log = logging.getLogger("pma")
SOURCES = config.CONFIG_PATH.parent / "verify_sources.local.yaml"
BATCH = 2_000_000


def _aggregate(batches, ts_col: str, count_col: str, prefix: str, lo=None, hi=None):
    """Per-ticker trade count and contract total, plus the time range seen."""
    parts, tmin, tmax = [], None, None
    for b in batches:
        df = b.to_pandas()
        df = df[df["ticker"].str.startswith(prefix)]
        ts = pd.to_datetime(df[ts_col], utc=True, format="ISO8601")
        keep = pd.Series(True, index=df.index)
        if lo is not None:
            keep &= ts >= lo
        if hi is not None:
            keep &= ts <= hi
        df, ts = df[keep], ts[keep]
        if df.empty:
            continue
        tmin = ts.min() if tmin is None else min(tmin, ts.min())
        tmax = ts.max() if tmax is None else max(tmax, ts.max())
        g = df.assign(c=pd.to_numeric(df[count_col], errors="coerce")).groupby("ticker")["c"]
        parts.append(pd.DataFrame({"n": g.size(), "contracts": g.sum()}))
    if not parts:
        return pd.DataFrame(columns=["n", "contracts"]), None, None
    agg = pd.concat(parts).groupby(level=0).sum()
    return agg, tmin, tmax


def reference(globs: list[str], prefix: str, lo=None, hi=None):
    files = sorted({f for g in globs for f in glob.glob(g, recursive=True)})
    if not files:
        raise FileNotFoundError(f"no reference files match {globs}")

    def batches():
        for f in files:
            pf = pq.ParquetFile(f)
            count = "count_fp" if "count_fp" in pf.schema_arrow.names else "count"
            for b in pf.iter_batches(BATCH, columns=["ticker", "created_time", count]):
                yield b.rename_columns(["ticker", "created_time", "count"])

    return _aggregate(batches(), "created_time", "count", prefix, lo, hi) + (len(files),)


def backfill_files(clean_dir: Path, sport: str) -> list[Path]:
    root = clean_dir / config.s3_prefix() / f"sport={sport}" / "table=trades"
    files = sorted(root.rglob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"no backfilled trades for {sport} under {root}")
    return files


def backfill_range(files: list[Path]) -> tuple[pd.Timestamp, pd.Timestamp]:
    """[first Monday, last Monday + 7 days) from the week=YYYY-MM-DD folders."""
    weeks = sorted(pd.Timestamp(f.parent.name.split("=", 1)[1], tz="UTC") for f in files)
    return weeks[0], weeks[-1] + pd.Timedelta(days=7) - pd.Timedelta(microseconds=1)


def backfill(files: list[Path], prefix: str, lo, hi):

    def batches():
        for f in files:
            yield from pq.ParquetFile(f).iter_batches(BATCH, columns=["ticker", "ts", "contracts"])

    return _aggregate(batches(), "ts", "contracts", prefix, lo, hi)


def compare(ref: pd.DataFrame, new: pd.DataFrame, tol: float = 1e-6) -> dict:
    both = ref.add_suffix("_ref").join(new.add_suffix("_new"), how="outer").fillna(0)
    only_ref = both[(both.n_new == 0) & (both.n_ref > 0)]
    only_new = both[(both.n_ref == 0) & (both.n_new > 0)]
    shared = both[(both.n_ref > 0) & (both.n_new > 0)]
    exact = (shared.n_ref == shared.n_new) & ((shared.contracts_ref - shared.contracts_new).abs() <= tol * shared.contracts_ref.clip(lower=1))
    differ = shared[~exact].assign(diff=lambda d: d.n_new - d.n_ref).sort_values("diff", key=abs, ascending=False)
    return {
        "markets": {"reference": int((both.n_ref > 0).sum()), "backfill": int((both.n_new > 0).sum()),
                    "both": len(shared), "exact_match": int(exact.sum()), "differ": len(differ),
                    "only_reference": len(only_ref), "only_backfill": len(only_new)},
        "trades": {"reference": int(both.n_ref.sum()), "backfill": int(both.n_new.sum()),
                   "in_exact_markets": int(shared[exact].n_ref.sum())},
        "contracts": {"reference": round(float(both.contracts_ref.sum()), 2),
                      "backfill": round(float(both.contracts_new.sum()), 2)},
        "examples": {
            "differ": differ.head(10)[["n_ref", "n_new"]].astype(int).reset_index().to_dict("records"),
            "only_reference": only_ref.head(10).index.tolist(),
            "only_backfill": only_new.head(10).index.tolist(),
        },
    }


def verify_sport(sport: config.Sport, globs: list[str], clean_dir: Path) -> dict:
    prefix = sport.series + "-"
    files = backfill_files(clean_dir, sport.name)
    b_lo, b_hi = backfill_range(files)  # compare only the time both sources cover
    ref, lo, hi, n_files = reference(globs, prefix, b_lo, b_hi)
    new, _, _ = backfill(files, prefix, lo, hi)
    out = {"sport": sport.name, "reference_files": n_files,
           "window": [str(lo), str(hi)], **compare(ref, new)}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sports", nargs="*", help="default: every sport listed in the sources file")
    ap.add_argument("--sources", type=Path, default=SOURCES)
    ap.add_argument("--clean-dir", type=Path, default=Path("data/clean"))
    ap.add_argument("--out", type=Path, default=Path("data/verify"))
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    config.load_dotenv()
    cfg, sources = config.load(), yaml.safe_load(a.sources.read_text())

    bad = 0
    for name in a.sports or list(sources):
        r = verify_sport(cfg.sports[name], sources[name], a.clean_dir)
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / f"{name}.json").write_text(json.dumps(r, indent=1, default=str))
        m, t = r["markets"], r["trades"]
        pct = 100 * m["exact_match"] / m["both"] if m["both"] else 0
        log.info(
            "%s: %s/%s shared markets match exactly (%.2f%%); trades %s reference vs %s backfill; "
            "%d markets differ, %d only in reference, %d only in backfill -> %s",
            name, f"{m['exact_match']:,}", f"{m['both']:,}", pct, f"{t['reference']:,}",
            f"{t['backfill']:,}", m["differ"], m["only_reference"], m["only_backfill"],
            a.out / f"{name}.json",
        )
        bad += m["differ"] + m["only_reference"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
