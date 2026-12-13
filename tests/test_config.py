import datetime as dt

import pytest

from pma import config


def test_loads_all_sports():
    cfg = config.load()
    assert cfg.backfill_start == dt.date(2025, 4, 16)
    assert set(cfg.sports) == {"NBA", "NHL", "NFL", "MLB", "NCAAB", "ATP", "ATP_CHALLENGER"}
    assert all(s.series.startswith("KX") for s in cfg.sports.values())


def test_in_season():
    nfl = config.load().sports["NFL"]
    assert nfl.in_season(dt.date(2026, 1, 10))
    assert not nfl.in_season(dt.date(2026, 6, 1))


def test_bad_months_rejected(tmp_path):
    p = tmp_path / "sports.yaml"
    p.write_text(
        "backfill_start: 2025-04-16\n"
        "sports:\n  X:\n    series: KXX\n    season_months: [13]\n    first_data: 2025-01-01\n"
    )
    with pytest.raises(ValueError):
        config.load(p)


def test_bucket_from_env(monkeypatch):
    monkeypatch.delenv("PMA_BUCKET", raising=False)
    with pytest.raises(RuntimeError):
        config.bucket()
    monkeypatch.setenv("PMA_BUCKET", "example-bucket")
    assert config.bucket() == "example-bucket"
