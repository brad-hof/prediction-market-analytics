import pandas as pd
import pyarrow as pa

from pma import transform


def raw_trade(tid="a", price="0.4100", count="10.00", side="yes", ts="2026-12-01T01:02:03.456Z", live=True):
    t = {"trade_id": tid, "ticker": "T", "created_time": ts, "taker_side": side}
    if live:
        t |= {"yes_price_dollars": price, "count_fp": count}
    else:
        t |= {"yes_price": price, "count": count}
    return t


def test_clean_trades_types_and_values():
    df, rep = transform.clean_trades([raw_trade(), raw_trade("b", side="no", live=False)])
    assert list(df.columns) == transform.TRADES_SCHEMA.names
    assert df["price"].tolist() == [41, 41] and df["price"].dtype == "uint8"
    assert df["taker_yes"].tolist() == [True, False]
    assert df["ts"].iloc[0] == pd.Timestamp("2026-12-01T01:02:03.456Z")
    assert rep.rows_in == rep.rows_out == 2 and rep.dropped == {}


def test_clean_trades_drops_bad_rows_and_says_why():
    raw = [
        raw_trade("ok"),
        raw_trade("ok"),  # duplicate
        raw_trade("zero", price="0.0000"),
        raw_trade("frac", price="0.4150"),
        raw_trade("nocount", count="0"),
        raw_trade("side", side="maybe"),
        raw_trade("time", ts="not a time"),
        {"trade_id": None, "ticker": "T"},
    ]
    df, rep = transform.clean_trades(raw)
    assert df["trade_id"].tolist() == ["ok"]
    assert rep.dropped == {
        "duplicate trade_id": 1,
        "price not a whole cent from 1 to 99": 2,
        "contracts missing or not positive": 1,
        "unknown taker side": 1,
        "bad timestamp": 1,
        "missing id or ticker": 1,
    }
    assert rep.rows_out == 1 and rep.rows_in == 8


def test_clean_trades_handles_empty_week():
    df, rep = transform.clean_trades([])
    assert df.empty and rep.rows_out == 0
    assert transform.to_arrow(df, transform.TRADES_SCHEMA).schema == transform.TRADES_SCHEMA


def test_clean_candles_live_and_historical_field_names():
    live = {
        "ticker": "T", "end_period_ts": 1796000000, "volume_fp": "2.5", "open_interest_fp": "100",
        "yes_bid": {"open_dollars": "0.40", "high_dollars": "0.41", "low_dollars": "0.39", "close_dollars": "0.40"},
        "yes_ask": {"open_dollars": "0.42", "high_dollars": "0.43", "low_dollars": "0.41", "close_dollars": "0.42"},
    }
    hist = {
        "ticker": "T", "end_period_ts": 1796000060, "volume": "1", "open_interest": "99",
        "yes_bid": {"open": "0.30", "high": "0.30", "low": "0.30", "close": "0.30"},
        "yes_ask": {},  # no asks that minute
    }
    df, rep = transform.clean_candles([hist, live, live])
    assert list(df.columns) == transform.CANDLES_SCHEMA.names
    assert df["bid_h"].tolist() == [0.41, 0.30]
    assert df["ask_c"].isna().tolist() == [False, True]
    assert df["volume"].tolist() == [2.5, 1.0]
    assert df["ts"].iloc[0] == pd.Timestamp(1796000000, unit="s", tz="UTC")
    assert rep.dropped == {"duplicate ticker and minute": 1}
    table = transform.to_arrow(df, transform.CANDLES_SCHEMA)
    assert table.schema == transform.CANDLES_SCHEMA


def test_clean_markets():
    raw = [
        {"ticker": "B", "event_ticker": "E", "status": "finalized", "result": "yes",
         "open_time": "2026-12-01T00:00:00Z", "close_time": "2026-12-02T00:00:00Z",
         "settlement_ts": "2026-12-02T00:05:00.123Z", "volume_fp": "1234.5"},
        {"ticker": "A", "event_ticker": "E", "status": "active", "result": "",
         "open_time": "2026-12-01T00:00:00Z", "close_time": "2026-12-20T00:00:00Z"},
    ]
    df, _ = transform.clean_markets(raw)
    assert df["ticker"].tolist() == ["A", "B"]
    assert df["result"].isna().tolist() == [True, False]
    assert df["settlement_ts"].isna().tolist() == [True, False]
    assert transform.to_arrow(df, transform.MARKETS_SCHEMA).schema == transform.MARKETS_SCHEMA


def test_schemas_are_stable():
    assert transform.TRADES_SCHEMA.field("price").type == pa.uint8()
    assert str(transform.TRADES_SCHEMA.field("ts").type) == "timestamp[us, tz=UTC]"
