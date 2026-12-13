import datetime as dt
import json

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from pma import backfill, verify, weekly
from pma.config import Sport

SPORT = Sport("NBA", "KXNBAGAME", frozenset(range(1, 13)), dt.date(2025, 1, 1))


def test_weeks_between_covers_partial_weeks():
    weeks = backfill.weeks_between(dt.date(2025, 4, 16), dt.date(2025, 5, 1))
    assert weeks[0] == dt.date(2025, 4, 14) and weeks[-1] == dt.date(2025, 4, 28)
    assert all(w.weekday() == 0 for w in weeks) and len(weeks) == 3


def test_first_market_week_uses_earliest_open_but_not_before_floor():
    ms = [{"open_time": "2025-10-01T00:00:00Z"}, {"open_time": "2025-09-20T00:00:00Z"}, {}]
    assert backfill.first_market_week(ms, dt.date(2025, 4, 16)) == dt.date(2025, 9, 20)
    assert backfill.first_market_week(ms, dt.date(2025, 9, 25)) == dt.date(2025, 9, 25)
    assert backfill.first_market_week([], dt.date(2025, 4, 16)) == dt.date(2025, 4, 16)


class FakeClient:
    def __init__(self):
        self.calls = 0
        self.retries = 0

    def paginate(self, path, key, params):
        self.calls += 1
        if key == "markets" and path == "/markets":
            return iter([{"ticker": "KXNBAGAME-A", "open_time": "2026-11-23T00:00:00Z",
                          "close_time": "2026-12-01T00:00:00Z"}])
        return iter([])

    def historical_cutoff(self):
        return {}

    def get(self, *a, **k):
        return {"candlesticks": []}


def test_pull_sport_resumes_and_removes_raw(tmp_path, monkeypatch):
    seen = []

    def fake_run_sport(sport, week, **kw):
        seen.append(week)
        raw = kw["raw_dir"] / sport.name / week.isoformat()
        raw.mkdir(parents=True)
        (raw / "trades.jsonl.gz").write_text("x")
        return {"tables": {"trades": {"rows": 5}, "candles": {"rows": 2}, "markets": {"rows": 1}}}

    monkeypatch.setattr(weekly, "run_sport", fake_run_sport)
    state = tmp_path / "state"
    (state / "NBA").mkdir(parents=True)
    (state / "NBA" / "2026-11-23.json").write_text("{}")  # this week finished in an earlier run
    out = backfill.pull_sport(
        SPORT, client=FakeClient(), start=dt.date(2025, 4, 16), last_week=dt.date(2026, 12, 7),
        raw_dir=tmp_path / "raw", clean_dir=tmp_path / "clean", state_dir=state, keep_raw=False,
    )
    assert seen == [dt.date(2026, 11, 30), dt.date(2026, 12, 7)]
    assert out["trades"] == 10 and out["weeks"] == 2
    assert json.loads((state / "NBA" / "2026-12-07.json").read_text())["tables"]["trades"]["rows"] == 5
    assert not any((tmp_path / "raw" / "NBA").iterdir())


def write(path, df):
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), path)


def test_verify_sport_matches_per_market(tmp_path, monkeypatch):
    monkeypatch.setenv("PMA_PREFIX", "pma")
    ref = pd.DataFrame({
        "ticker": ["KXNBAGAME-A", "KXNBAGAME-A", "KXNBAGAME-B", "KXNBAGAME-C", "OTHER-X"],
        "created_time": ["2026-11-01T00:00:00Z", "2026-11-02T00:00:00.5Z", "2026-11-02T00:00:00Z",
                         "2026-11-03T00:00:00Z", "2026-11-03T00:00:00Z"],
        "count_fp": [1.0, 2.0, 5.0, 1.0, 9.0],
    })
    write(tmp_path / "ref" / "r.parquet", ref)
    ts = pd.to_datetime(["2026-11-01T00:00:00", "2026-11-02T00:00:00.5", "2026-11-02T00:00:00", "2026-11-02T01:00:00",
                         "2026-11-20T00:00:00"], utc=True, format="ISO8601")
    new = pd.DataFrame({
        "ticker": ["KXNBAGAME-A", "KXNBAGAME-A", "KXNBAGAME-B", "KXNBAGAME-B", "KXNBAGAME-D"],
        "ts": ts, "contracts": [1.0, 2.0, 5.0, 3.0, 4.0],
    })
    # two weekly files: the backfill covers 2026-10-26 to 2026-11-22, the reference ends 11-03
    root = tmp_path / "clean" / "pma/sport=NBA/table=trades"
    write(root / "week=2026-10-26/part-0.parquet", new.iloc[:1])
    write(root / "week=2026-11-16/part-0.parquet", new.iloc[1:])

    r = verify.verify_sport(SPORT, [str(tmp_path / "ref" / "*.parquet")], tmp_path / "clean")
    assert r["markets"] == {"reference": 3, "backfill": 2, "both": 2, "exact_match": 1, "differ": 1,
                            "only_reference": 1, "only_backfill": 0}  # D is after the reference ends
    assert r["examples"]["differ"] == [{"ticker": "KXNBAGAME-B", "n_ref": 1, "n_new": 2}]
    assert r["examples"]["only_reference"] == ["KXNBAGAME-C"]
    assert r["trades"]["in_exact_markets"] == 2
