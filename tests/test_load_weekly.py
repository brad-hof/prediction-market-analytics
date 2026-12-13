import datetime as dt
import gzip
import json

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from pma import load, weekly
from pma.config import Sport

WEEK = dt.date(2026, 11, 30)


class FakeS3:
    """Stores objects in memory and reports back what it received, like S3 would."""

    def __init__(self, corrupt=False):
        self.objects, self.corrupt = {}, corrupt

    def put_object(self, Bucket, Key, Body, ChecksumSHA256, ContentType):
        data = Body.read()
        self.objects[(Bucket, Key)] = (data[:-1] if self.corrupt else data, ChecksumSHA256)

    def head_object(self, Bucket, Key, ChecksumMode):
        data, checksum = self.objects[(Bucket, Key)]
        return {"ContentLength": len(data), "ChecksumSHA256": checksum, "VersionId": "v1"}


def test_s3_key_layout():
    assert (
        load.s3_key("pma", "NBA", "trades", WEEK)
        == "pma/sport=NBA/table=trades/week=2026-11-30/part-0.parquet"
    )


def test_write_and_upload_round_trip(tmp_path):
    table = pa.table({"x": [1, 2, 3]})
    path = load.write_parquet(table, tmp_path / "a" / "part-0.parquet")
    assert pq.read_table(path).equals(table)
    assert not list(tmp_path.rglob("*.tmp"))
    s3 = FakeS3()
    info = load.upload(path, "bucket", "k", s3)
    assert info["bytes"] == path.stat().st_size and ("bucket", "k") in s3.objects


def test_upload_fails_if_s3_copy_differs(tmp_path):
    path = load.write_parquet(pa.table({"x": [1]}), tmp_path / "p.parquet")
    with pytest.raises(RuntimeError, match="does not match"):
        load.upload(path, "bucket", "k", FakeS3(corrupt=True))


def test_last_complete_week():
    assert weekly.last_complete_week(dt.date(2026, 12, 13)) == WEEK  # Sunday -> week before
    assert weekly.last_complete_week(dt.date(2026, 12, 7)) == WEEK  # Monday -> week just ended
    assert weekly.last_complete_week(dt.date(2026, 12, 14)) == dt.date(2026, 12, 7)


def test_check_window_rejects_rows_from_other_weeks():
    start = dt.datetime(2026, 11, 30, tzinfo=dt.UTC)
    end = start + dt.timedelta(days=7)
    inside = pd.DataFrame({"ts": pd.to_datetime([start, end - dt.timedelta(microseconds=1)])})
    weekly.check_window("trades", inside, start, end)
    with pytest.raises(ValueError, match="outside the week"):
        weekly.check_window("trades", pd.DataFrame({"ts": pd.to_datetime([end])}), start, end)
    # a candle stamped at `end` covers the last minute of this week, so it belongs here
    weekly.check_window("candles", pd.DataFrame({"ts": pd.to_datetime([end])}), start, end)


def write_raw(folder, trades, candles, markets):
    folder.mkdir(parents=True)
    for name, rows in (("trades", trades), ("candles", candles), ("markets", markets)):
        with gzip.open(folder / f"{name}.jsonl.gz", "wt") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)


def test_run_sport_from_saved_raw_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("PMA_BUCKET", "test-bucket")
    monkeypatch.setenv("PMA_PREFIX", "pma")
    write_raw(
        tmp_path / "raw" / "NBA" / WEEK.isoformat(),
        trades=[{"trade_id": "1", "ticker": "T", "created_time": "2026-12-01T00:00:00Z",
                 "yes_price_dollars": "0.55", "count_fp": "3", "taker_side": "no"}],
        candles=[],  # an empty table is skipped, not written
        markets=[{"ticker": "T", "open_time": "2026-11-30T00:00:00Z",
                  "close_time": "2026-12-02T00:00:00Z", "result": "yes", "volume_fp": "3"}],
    )
    s3 = FakeS3()
    sport = Sport("NBA", "KXNBAGAME", frozenset(range(1, 13)), dt.date(2025, 1, 1))
    summary = weekly.run_sport(
        sport, WEEK, client=None, raw_dir=tmp_path / "raw", clean_dir=tmp_path / "clean",
        from_raw=True, upload=True, s3=s3,
    )
    assert summary["tables"]["trades"]["rows"] == 1
    assert "s3" not in summary["tables"]["candles"]
    keys = sorted(k for _, k in s3.objects)
    assert keys == [
        "pma/sport=NBA/table=markets/week=2026-11-30/part-0.parquet",
        "pma/sport=NBA/table=trades/week=2026-11-30/part-0.parquet",
    ]
    local = pq.read_table(tmp_path / "clean" / keys[1]).to_pandas()
    assert local["price"].tolist() == [55] and local["taker_yes"].tolist() == [False]
