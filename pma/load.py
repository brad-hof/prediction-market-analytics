"""Write cleaned tables to Parquet and upload them to S3, one file per sport, table and week.

S3 layout (Hive-style folders, so Athena, DuckDB and Pandas read a folder as one table):
    s3://<bucket>/<prefix>/sport=NBA/table=trades/week=2026-11-30/part-0.parquet

Re-running a week writes the same key again, so a week is never stored twice. The bucket has
versioning on, so the previous upload is kept as an older version.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import logging
from pathlib import Path

import boto3
import pyarrow as pa
import pyarrow.parquet as pq

log = logging.getLogger(__name__)


def s3_key(prefix: str, sport: str, table: str, week: dt.date) -> str:
    return f"{prefix}/sport={sport}/table={table}/week={week.isoformat()}/part-0.parquet"


def write_parquet(table: pa.Table, path: Path) -> Path:
    """Write zstd-compressed Parquet atomically (a temp file renamed into place)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(path)
    return path


def sha256_b64(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return base64.b64encode(h.digest()).decode()


def upload(path: Path, bucket: str, key: str, s3=None) -> dict:
    """Upload one file with a SHA-256 checksum, then confirm S3 stored the same bytes.

    put_object sends the checksum with the request, so S3 rejects the upload if the bytes it
    receives don't match. Weekly files are far below put_object's 5 GB limit.
    """
    s3 = s3 or boto3.client("s3")
    checksum = sha256_b64(path)
    with path.open("rb") as body:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ChecksumSHA256=checksum,
            ContentType="application/vnd.apache.parquet",
        )
    head = s3.head_object(Bucket=bucket, Key=key, ChecksumMode="ENABLED")
    size = path.stat().st_size
    if head["ContentLength"] != size or head.get("ChecksumSHA256") != checksum:
        raise RuntimeError(f"s3://{bucket}/{key} does not match {path} after upload")
    log.info("uploaded s3://%s/%s (%d bytes, sha256 verified)", bucket, key, size)
    return {"key": key, "bytes": size, "sha256": checksum, "version": head.get("VersionId")}
