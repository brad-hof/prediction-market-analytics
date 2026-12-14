"""Read the week-partitioned dataset, from S3 (default) or from the local backfill output.

Every file is <prefix>/sport=<S>/table=<trades|candles|markets>/week=<Monday>/part-0.parquet.
From S3, a file is downloaded once into data/cache/ and fetched again only if its ETag changes.
Per-week summaries the analyses compute are cached the same way (data/cache/agg/), so a weekly
run reads only the new week's files.

    uv run python -m pma.dataset status                      # weeks stored per sport and table
    uv run python -m pma.dataset status --week 2026-12-07    # is this week there for every sport?
    uv run python -m pma.dataset status --local              # the local backfill output instead
    uv run python -m pma.dataset stats                       # rows, weeks and size per sport and table
    uv run python -m pma.dataset stats --markdown            # the same, as a Markdown table
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import re
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from pma import config

TABLES = ("trades", "candles", "markets")
_KEY = re.compile(
    r"sport=(?P<sport>[^/]+)/table=(?P<table>[^/]+)/week=(?P<week>\d{4}-\d{2}-\d{2})/part-0\.parquet$"
)


@dataclass(frozen=True)
class Part:
    """One stored file: a sport, table and week."""

    sport: str
    table: str
    week: dt.date
    key: str  # path below the bucket (S3) or below data/clean (local)
    version: str  # S3 ETag, or size and modification time for a local file
    size: int = 0  # bytes


def parse_key(key: str, version: str, size: int = 0) -> Part | None:
    m = _KEY.search(key)
    if not m:
        return None
    return Part(m["sport"], m["table"], dt.date.fromisoformat(m["week"]), key, version, size)


class Dataset:
    def __init__(
        self,
        source: str = "s3",
        *,
        data_dir: Path = Path("data"),
        bucket: str | None = None,
        prefix: str | None = None,
        s3=None,
    ):
        if source not in ("s3", "local"):
            raise ValueError("source must be 's3' or 'local'")
        self.source = source
        self.prefix = prefix or config.s3_prefix()
        self.clean_dir, self.cache_dir = data_dir / "clean", data_dir / "cache"
        self.bucket = (bucket or config.bucket()) if source == "s3" else None
        self._s3 = s3
        self._parts: list[Part] | None = None

    @property
    def s3(self):
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3")
        return self._s3

    # ---------- what is stored ----------

    def parts(self) -> list[Part]:
        if self._parts is None:
            found = self._list_s3() if self.source == "s3" else self._list_local()
            self._parts = sorted(found, key=lambda p: (p.sport, p.table, p.week))
        return self._parts

    def _list_s3(self) -> Iterable[Part]:
        pages = self.s3.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=self.prefix + "/"
        )
        for page in pages:
            for obj in page.get("Contents", []):
                part = parse_key(obj["Key"], obj["ETag"].strip('"'), obj.get("Size", 0))
                if part:
                    yield part

    def _list_local(self) -> Iterable[Part]:
        for path in self.clean_dir.glob(f"{self.prefix}/sport=*/table=*/week=*/part-0.parquet"):
            st = path.stat()
            key = path.relative_to(self.clean_dir).as_posix()
            part = parse_key(key, f"{st.st_size}-{st.st_mtime_ns}", st.st_size)
            if part:
                yield part

    def find(
        self, table: str, sports: Iterable[str] | None = None, weeks: Iterable[dt.date] | None = None
    ) -> list[Part]:
        sports = set(sports) if sports else None
        weeks = set(weeks) if weeks else None
        return [
            p for p in self.parts()
            if p.table == table
            and (sports is None or p.sport in sports)
            and (weeks is None or p.week in weeks)
        ]

    def sports(self) -> list[str]:
        return sorted({p.sport for p in self.parts()})

    def weeks(self, table: str = "trades", sports: Iterable[str] | None = None) -> list[dt.date]:
        return sorted({p.week for p in self.find(table, sports)})

    # ---------- reading ----------

    def path(self, part: Part) -> Path:
        """A local path to the file, downloading it from S3 first if needed."""
        if self.source == "local":
            return self.clean_dir / part.key
        dest = self.cache_dir / part.key
        tag = dest.with_name(dest.name + ".etag")
        if dest.exists() and tag.exists() and tag.read_text() == part.version:
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        self.s3.download_file(self.bucket, part.key, str(tmp))
        tmp.replace(dest)
        tag.write_text(part.version)
        return dest

    def num_rows(self, part: Part) -> int:
        """Rows in one file, from its Parquet footer only (no full download)."""
        if self.source == "local":
            return pq.ParquetFile(self.clean_dir / part.key).metadata.num_rows
        cached = self.cache_dir / part.key
        tag = cached.with_name(cached.name + ".etag")
        if cached.exists() and tag.exists() and tag.read_text() == part.version:
            return pq.ParquetFile(cached).metadata.num_rows
        return pq.read_metadata(f"{self.bucket}/{part.key}", filesystem=self._arrow_s3()).num_rows

    def _arrow_s3(self):
        """A pyarrow S3 filesystem using boto3's credentials, so `aws login` sessions work too."""
        if not hasattr(self, "_fs"):
            import boto3
            from pyarrow import fs

            session = boto3.Session()
            creds = session.get_credentials().get_frozen_credentials()
            self._fs = fs.S3FileSystem(
                access_key=creds.access_key, secret_key=creds.secret_key,
                session_token=creds.token, region=session.region_name or "us-east-2",
            )
        return self._fs

    def read(self, part: Part, columns: list[str] | None = None) -> pd.DataFrame:
        return pq.read_table(self.path(part), columns=columns).to_pandas()

    def read_all(
        self,
        table: str,
        sports: Iterable[str] | None = None,
        weeks: Iterable[dt.date] | None = None,
        columns: list[str] | None = None,
    ) -> pd.DataFrame:
        """Several files as one DataFrame, with `sport` and `week` columns added."""
        frames = [
            self.read(p, columns).assign(sport=p.sport, week=p.week)
            for p in self.find(table, sports, weeks)
        ]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def memo(self, name: str, part: Part, fn: Callable[[pd.DataFrame], pd.DataFrame],
             columns: list[str] | None = None) -> pd.DataFrame:
        """fn(the file's rows), cached per file version under data/cache/agg/<name>/."""
        digest = hashlib.sha1(f"{self.source}:{part.key}:{part.version}".encode()).hexdigest()[:12]
        f = self.cache_dir / "agg" / name / f"{part.sport}_{part.table}_{part.week}_{digest}.parquet"
        if f.exists():
            return pd.read_parquet(f)
        out = fn(self.read(part, columns))
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        out.to_parquet(tmp, index=False)
        tmp.replace(f)
        return out


def latest_markets(ds: Dataset, sports: Iterable[str] | None = None,
                   through: dt.date | None = None) -> pd.DataFrame:
    """One row per market: the newest stored copy, preferring a copy that has a settled result."""
    weeks = [w for w in ds.weeks("markets", sports) if through is None or w <= through]
    df = ds.read_all("markets", sports, weeks)
    if df.empty:
        return df
    df["settled"] = df["result"].isin(["yes", "no"])
    df = df.sort_values(["settled", "week"]).drop_duplicates("ticker", keep="last")
    return df.drop(columns="settled").set_index("ticker")


def stats(ds: Dataset, workers: int = 16) -> pd.DataFrame:
    """Per sport and table: files, rows, bytes and the first and last week stored."""
    parts = ds.parts()
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(ds.num_rows, parts))
    df = pd.DataFrame({
        "sport": [p.sport for p in parts], "table": [p.table for p in parts],
        "week": [p.week for p in parts], "bytes": [p.size for p in parts], "rows": rows,
    })
    if df.empty:
        return df
    return (
        df.groupby(["sport", "table"], as_index=False)
        .agg(files=("week", "size"), rows=("rows", "sum"), bytes=("bytes", "sum"),
             first_week=("week", "min"), last_week=("week", "max"))
    )


def stats_table(st: pd.DataFrame, markdown: bool = False) -> str:
    """One row per sport (trades, candles and markets side by side) plus a total."""
    if st.empty:
        return "no files found"
    wide = st.pivot(index="sport", columns="table", values="rows").reindex(columns=list(TABLES)).fillna(0)
    span = st.groupby("sport").agg(first=("first_week", "min"), last=("last_week", "max"),
                                   weeks=("files", "max"), bytes=("bytes", "sum"))
    rows = []
    for sport in wide.index:
        r, sp = wide.loc[sport], span.loc[sport]
        rows.append([sport, f"{int(r['trades']):,}", f"{int(r['candles']):,}", f"{int(r['markets']):,}",
                     f"{sp['first']} to {sp['last']}", f"{int(sp['weeks'])}", f"{sp['bytes'] / 1e9:.2f} GB"])
    tot = wide.sum()
    rows.append(["**Total**" if markdown else "TOTAL", f"{int(tot['trades']):,}", f"{int(tot['candles']):,}",
                 f"{int(tot['markets']):,}", f"{span['first'].min()} to {span['last'].max()}", "",
                 f"{span['bytes'].sum() / 1e9:.2f} GB"])
    head = ["Sport", "Trades", "Candles (1-min)", "Market rows", "Weeks covered", "Weeks", "Parquet size"]
    if markdown:
        lines = ["| " + " | ".join(head) + " |", "|---|---:|---:|---:|---|---:|---:|"]
        return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in rows])
    widths = [max(len(str(x)) for x in col) for col in zip(head, *rows, strict=True)]
    fmt = lambda r: "  ".join(str(v).ljust(w) for v, w in zip(r, widths, strict=True))
    return "\n".join([fmt(head)] + [fmt(r) for r in rows])


# ---------- command line ----------

def status(ds: Dataset, week: dt.date | None) -> str:
    lines = []
    for sport in ds.sports():
        if week:
            have = [t for t in TABLES if ds.find(t, [sport], [week])]
            lines.append(f"{sport:15} {week}: {', '.join(have) if have else 'missing'}")
        else:
            ws = ds.weeks("trades", [sport])
            span = f"{ws[0]} to {ws[-1]}" if ws else "-"
            lines.append(f"{sport:15} {len(ws):3d} weeks of trades, {span}")
    return "\n".join(lines) or "no files found"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status", help="list what is stored")
    st.add_argument("--week", type=dt.date.fromisoformat, help="check one week (a Monday)")
    st.add_argument("--local", action="store_true", help="read data/clean instead of S3")
    sp = sub.add_parser("stats", help="rows, weeks and size per sport and table (reads file footers only)")
    sp.add_argument("--local", action="store_true", help="read data/clean instead of S3")
    sp.add_argument("--markdown", action="store_true", help="print a Markdown table")
    a = ap.parse_args(argv)
    config.load_dotenv()
    ds = Dataset("local" if a.local else "s3")
    print(f"source: {'data/clean (local)' if a.local else f's3://<bucket>/{ds.prefix}/'}")
    if a.cmd == "status":
        print(status(ds, a.week))
    else:
        print(stats_table(stats(ds), a.markdown))
    return 0


if __name__ == "__main__":
    sys.exit(main())
