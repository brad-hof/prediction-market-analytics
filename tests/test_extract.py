import datetime as dt

import pytest

from pma import extract
from pma.config import Sport
from tests.fakes import FakeResponse, fake_client

UTC = dt.UTC
START = dt.datetime(2026, 11, 30, tzinfo=UTC)  # a Monday
END = START + dt.timedelta(days=7)


def market(ticker, open_time, close_time, settlement_ts=None):
    m = {"ticker": ticker, "open_time": open_time, "close_time": close_time}
    if settlement_ts:
        m["settlement_ts"] = settlement_ts
    return m


def trade(tid, created, ticker="T"):
    return {"trade_id": tid, "created_time": created, "ticker": ticker}


def test_markets_in_window_keeps_only_overlapping():
    ms = [
        market("BEFORE", "2026-11-20T00:00:00Z", "2026-11-29T23:59:59Z"),
        market("SPANS_START", "2026-11-28T00:00:00Z", "2026-12-01T00:00:00Z"),
        market("INSIDE", "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z"),
        market("OPENS_AT_END", "2026-12-07T00:00:00Z", "2026-12-08T00:00:00Z"),
        # closed before the window but settled inside it: still counts
        market("LATE_SETTLE", "2026-11-28T00:00:00Z", "2026-11-29T00:00:00Z", "2026-11-30T01:00:00Z"),
        {"ticker": "NO_TIMES"},
    ]
    got = [m["ticker"] for m in extract.markets_in_window(ms, START, END)]
    assert got == ["INSIDE", "LATE_SETTLE", "SPANS_START"]


def test_list_markets_merges_historical_and_live():
    def handler(path, params):
        assert params["series_ticker"] == "KXNBAGAME"
        if path == "/historical/markets":
            return {"markets": [{"ticker": "A", "status": "old"}, {"ticker": "B", "status": "old"}]}
        return {"markets": [{"ticker": "B", "status": "new"}]}

    client, _ = fake_client(handler)
    got = {m["ticker"]: m["status"] for m in extract.list_markets(client, "KXNBAGAME")}
    assert got == {"A": "old", "B": "new"}


def test_fetch_trades_merges_dedupes_and_trims_to_window():
    hist = [trade("1", "2026-11-30T00:00:00Z"), trade("2", "2026-12-01T12:00:00.5Z")]
    live = [
        trade("2", "2026-12-01T12:00:00.5Z"),  # duplicate of a historical trade
        trade("3", "2026-12-06T23:59:59.999Z"),  # last moment inside the window
        trade("4", "2026-12-07T00:00:00Z"),  # first moment of next week: excluded
    ]

    def handler(path, params):
        assert params["min_ts"] == int(START.timestamp())
        return {"trades": hist if path == "/historical/trades" else live}

    client, calls = fake_client(handler)
    got = extract.fetch_trades(client, "T", START, END)
    assert [t["trade_id"] for t in got] == ["1", "2", "3"]
    assert [p for p, _ in calls] == ["/historical/trades", "/markets/trades"]


def candle(end_ts):
    return {"end_period_ts": end_ts, "yes_bid": {"close": "0.50"}}


def test_fetch_candles_prefers_historical_for_archived_markets_and_falls_back():
    m = market("T", "2026-11-30T00:00:00Z", "2026-11-30T02:00:00Z", "2026-11-30T03:00:00Z")
    s0 = int(START.timestamp())

    def handler(path, params):
        if path.startswith("/historical/"):
            return FakeResponse(404)
        return {"candlesticks": [candle(s0 + 60), candle(s0 + 120)]}

    client, calls = fake_client(handler)
    got = extract.fetch_candles(client, "KXNBAGAME", m, START, END, settled_cutoff=END)
    assert [c["end_period_ts"] for c in got] == [s0 + 60, s0 + 120]
    assert all(c["ticker"] == "T" for c in got)
    assert calls[0][0] == "/historical/markets/T/candlesticks"
    assert calls[1][0] == "/series/KXNBAGAME/markets/T/candlesticks"


def test_fetch_candles_chunks_long_ranges_and_dedupes_boundaries():
    m = market("T", "2026-11-30T00:00:00Z", "2026-12-10T00:00:00Z")
    s0 = int(START.timestamp())

    def handler(path, params):
        assert params["end_ts"] - params["start_ts"] <= extract.MAX_CANDLES_PER_REQUEST * 60
        # every chunk returns its own first and last minute, so neighbors overlap at the boundary
        return {"candlesticks": [candle(params["start_ts"]), candle(params["end_ts"])]}

    client, calls = fake_client(handler)
    got = extract.fetch_candles(client, "KXNBAGAME", m, START, END)
    ts = [c["end_period_ts"] for c in got]
    assert len(calls) == 3  # 7 days = 10,080 minutes -> 3 requests of at most 4,900
    assert ts == sorted(set(ts))
    assert ts[0] > s0 and ts[-1] == int(END.timestamp())  # candle ending at START is last week's


def test_fetch_candles_skips_markets_outside_window():
    m = market("T", "2026-12-08T00:00:00Z", "2026-12-09T00:00:00Z")
    client, _ = fake_client(lambda path, params: pytest.fail("should not call the API"))
    assert extract.fetch_candles(client, "KXNBAGAME", m, START, END) == []


def test_extract_end_to_end_with_fake_api():
    sport = Sport("NBA", "KXNBAGAME", frozenset(range(1, 13)), dt.date(2025, 1, 1))
    mkts = [market("KXNBAGAME-A", "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")]
    s1 = int(dt.datetime(2026, 12, 1, 1, tzinfo=UTC).timestamp())

    def handler(path, params):
        if path.endswith("/markets"):
            return {"markets": mkts if path == "/markets" else []}
        if path == "/historical/cutoff":
            return {"market_settled_ts": "2026-10-14T00:00:00Z"}
        if path.endswith("/trades"):
            live = path == "/markets/trades"
            return {"trades": [trade("x", "2026-12-01T01:00:00Z", "KXNBAGAME-A")] if live else []}
        return {"candlesticks": [candle(s1)]}

    client, _ = fake_client(handler)
    raw = extract.extract(client, sport, START, END, workers=2)
    assert [len(raw[k]) for k in ("markets", "trades", "candles")] == [1, 1, 1]


def test_week_bounds_requires_monday():
    assert extract.week_bounds(dt.date(2026, 11, 30)) == (START, END)
    with pytest.raises(ValueError):
        extract.week_bounds(dt.date(2026, 12, 1))
