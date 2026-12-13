"""Clean raw Kalshi JSON (from extract.py) into typed tables with Pandas.

trades:  trade_id, ticker, ts (UTC), price (YES price in cents, 1-99), contracts, taker_yes
candles: ticker, ts (UTC, end of the minute), bid/ask open-high-low-close in dollars,
         volume, open_interest

Kalshi's live endpoints add `_dollars` / `_fp` to field names and the historical endpoints
don't, so every field is looked up under all three spellings.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pyarrow as pa

log = logging.getLogger(__name__)

TRADES_SCHEMA = pa.schema([
    ("trade_id", pa.string()),
    ("ticker", pa.string()),
    ("ts", pa.timestamp("us", tz="UTC")),
    ("price", pa.uint8()),
    ("contracts", pa.float64()),
    ("taker_yes", pa.bool_()),
])

OHLC = ("o", "h", "l", "c")
_OHLC_NAMES = {"o": "open", "h": "high", "l": "low", "c": "close"}
CANDLES_SCHEMA = pa.schema(
    [("ticker", pa.string()), ("ts", pa.timestamp("us", tz="UTC"))]
    + [(f"{side}_{k}", pa.float64()) for side in ("bid", "ask") for k in OHLC]
    + [("volume", pa.float64()), ("open_interest", pa.float64())]
)


@dataclass
class Report:
    """What cleaning kept and dropped, so every run can say what happened to the data."""

    rows_in: int = 0
    rows_out: int = 0
    dropped: dict[str, int] = field(default_factory=dict)

    def drop(self, reason: str, n: int) -> None:
        if n:
            self.dropped[reason] = self.dropped.get(reason, 0) + int(n)


def _pick(d: dict | None, name: str):
    """A field under its plain, `_dollars` or `_fp` name (None if absent or empty)."""
    if not d:
        return None
    for key in (name, f"{name}_dollars", f"{name}_fp"):
        v = d.get(key)
        if v not in (None, ""):
            return v
    return None


def clean_trades(raw: list[dict]) -> tuple[pd.DataFrame, Report]:
    rep = Report(rows_in=len(raw))
    df = pd.DataFrame(
        {
            "trade_id": [t.get("trade_id") for t in raw],
            "ticker": [t.get("ticker") for t in raw],
            "created_time": [t.get("created_time") for t in raw],
            "yes_price": [_pick(t, "yes_price") for t in raw],
            "count": [_pick(t, "count") for t in raw],
            "taker_side": [t.get("taker_side") for t in raw],
        }
    )
    df["ts"] = pd.to_datetime(df["created_time"], utc=True, format="ISO8601", errors="coerce")
    price = pd.to_numeric(df["yes_price"], errors="coerce") * 100
    df["contracts"] = pd.to_numeric(df["count"], errors="coerce")

    bad = {
        "missing id or ticker": df["trade_id"].isna() | df["ticker"].isna(),
        "bad timestamp": df["ts"].isna(),
        "price not a whole cent from 1 to 99": ~(
            price.between(1, 99) & np.isclose(price, price.round())
        ),
        "contracts missing or not positive": ~(df["contracts"] > 0),
        "unknown taker side": ~df["taker_side"].isin(["yes", "no"]),
    }
    keep = pd.Series(True, index=df.index)
    for reason, mask in bad.items():
        rep.drop(reason, (mask & keep).sum())  # count each row once, under its first problem
        keep &= ~mask
    df, price = df[keep], price[keep]

    out = pd.DataFrame(
        {
            "trade_id": df["trade_id"].astype(str),
            "ticker": df["ticker"].astype(str),
            "ts": df["ts"].astype("datetime64[us, UTC]"),
            "price": price.round().astype("uint8"),
            "contracts": df["contracts"].astype("float64"),
            "taker_yes": df["taker_side"].eq("yes"),
        }
    )
    before = len(out)
    out = out.drop_duplicates("trade_id")
    rep.drop("duplicate trade_id", before - len(out))
    out = out.sort_values(["ticker", "ts", "trade_id"], ignore_index=True)
    rep.rows_out = len(out)
    return out, rep


def clean_candles(raw: list[dict]) -> tuple[pd.DataFrame, Report]:
    rep = Report(rows_in=len(raw))
    cols: dict[str, list] = {
        "ticker": [c.get("ticker") for c in raw],
        "end_period_ts": [c.get("end_period_ts") for c in raw],
    }
    for side, src in (("bid", "yes_bid"), ("ask", "yes_ask")):
        for k in OHLC:
            cols[f"{side}_{k}"] = [_pick(c.get(src), _OHLC_NAMES[k]) for c in raw]
    cols["volume"] = [_pick(c, "volume") for c in raw]
    cols["open_interest"] = [_pick(c, "open_interest") for c in raw]
    df = pd.DataFrame(cols)

    num = [c for c in df.columns if c not in ("ticker", "end_period_ts")]
    df[num] = df[num].apply(pd.to_numeric, errors="coerce").astype("float64")
    df["end_period_ts"] = pd.to_numeric(df["end_period_ts"], errors="coerce")

    bad = {
        "missing ticker": df["ticker"].isna(),
        "bad timestamp": df["end_period_ts"].isna(),
    }
    keep = pd.Series(True, index=df.index)
    for reason, mask in bad.items():
        rep.drop(reason, (mask & keep).sum())
        keep &= ~mask
    df = df[keep].copy()

    df["ts"] = pd.to_datetime(df["end_period_ts"].astype("int64"), unit="s", utc=True).astype(
        "datetime64[us, UTC]"
    )
    before = len(df)
    df = df.drop_duplicates(["ticker", "ts"])
    rep.drop("duplicate ticker and minute", before - len(df))
    out = df[CANDLES_SCHEMA.names].sort_values(["ticker", "ts"], ignore_index=True)
    out["ticker"] = out["ticker"].astype(str)
    rep.rows_out = len(out)
    return out, rep


MARKETS_SCHEMA = pa.schema([
    ("ticker", pa.string()),
    ("event_ticker", pa.string()),
    ("title", pa.string()),
    ("yes_sub_title", pa.string()),
    ("status", pa.string()),
    ("result", pa.string()),
    ("open_time", pa.timestamp("us", tz="UTC")),
    ("close_time", pa.timestamp("us", tz="UTC")),
    ("settlement_ts", pa.timestamp("us", tz="UTC")),
    ("volume", pa.float64()),
])


def clean_markets(raw: list[dict]) -> tuple[pd.DataFrame, Report]:
    """One row per market open during the week, as it looked when the week was pulled.
    A market spanning two weeks appears in both, each time with its state at that pull."""
    rep = Report(rows_in=len(raw))
    df = pd.DataFrame(
        {k: [m.get(k) for m in raw] for k in MARKETS_SCHEMA.names if k != "volume"}
    )
    df["volume"] = pd.to_numeric(pd.Series([_pick(m, "volume") for m in raw]), errors="coerce")
    for c in ("open_time", "close_time", "settlement_ts"):
        df[c] = pd.to_datetime(df[c], utc=True, format="ISO8601", errors="coerce").astype(
            "datetime64[us, UTC]"
        )
    df["result"] = df["result"].replace("", None)
    missing = df["ticker"].isna()
    rep.drop("missing ticker", missing.sum())
    df = df[~missing].drop_duplicates("ticker").sort_values("ticker", ignore_index=True)
    rep.rows_out = len(df)
    return df, rep


def to_arrow(df: pd.DataFrame, schema: pa.Schema) -> pa.Table:
    """Convert with the exact schema, so every weekly file has identical column types."""
    return pa.Table.from_pandas(df[schema.names], schema=schema, preserve_index=False)
