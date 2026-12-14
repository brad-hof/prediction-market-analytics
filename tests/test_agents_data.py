"""Tests for the code behind the agents: dataset access, market checks and portfolio tracking."""

import base64
import datetime as dt

import pandas as pd
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pma import edge, portfolio
from pma.dataset import Dataset, latest_markets, parse_key
from tests.fakes import FakeResponse, fake_client

W1, W2 = dt.date(2026, 11, 30), dt.date(2026, 12, 7)
UTC = "UTC"


def ts(s):
    return pd.Timestamp(s, tz=UTC)


def write(root, sport, table, week, df):
    path = root / "clean" / "pma" / f"sport={sport}" / f"table={table}" / f"week={week}" / "part-0.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return path


def markets_df(rows):
    return pd.DataFrame(rows, columns=["ticker", "event_ticker", "title", "result"])


@pytest.fixture
def local_ds(tmp_path):
    """Two weeks of NHL: market A (YES won) trades at 60-62¢, B (lost) at 38-40¢."""
    trades = lambda rows: pd.DataFrame(rows, columns=["ticker", "ts", "price", "contracts", "taker_yes"])
    write(tmp_path, "NHL", "trades", W1, trades([
        ("A", ts("2026-11-30 01:00"), 60, 10.0, True),
        ("B", ts("2026-11-30 01:00"), 40, 10.0, False),
    ]))
    write(tmp_path, "NHL", "trades", W2, trades([
        ("A", ts("2026-12-07 01:00"), 61, 5.0, True),
        ("A", ts("2026-12-07 02:00"), 62, 5.0, False),
        ("B", ts("2026-12-07 01:00"), 38, 4.0, False),
    ]))
    write(tmp_path, "NHL", "markets", W1, markets_df([("A", "NHL-G1", "A wins", None), ("B", "NHL-G1", "B wins", None)]))
    write(tmp_path, "NHL", "markets", W2, markets_df([("A", "NHL-G1", "A wins", "yes"), ("B", "NHL-G1", "B wins", "no")]))
    candles = pd.DataFrame({"ticker": ["A", "A", "A"], "bid_c": [0.59, 0.60, None], "ask_c": [0.61, 0.63, 0.7]})
    write(tmp_path, "NHL", "candles", W2, candles)
    return Dataset("local", data_dir=tmp_path)


# ---------- dataset ----------

def test_parse_key():
    p = parse_key("pma/sport=NBA/table=trades/week=2026-12-07/part-0.parquet", "abc")
    assert (p.sport, p.table, p.week, p.version) == ("NBA", "trades", W2, "abc")
    assert parse_key("pma/sport=NBA/other.txt", "x") is None


def test_local_dataset_lists_and_reads(local_ds):
    assert local_ds.sports() == ["NHL"]
    assert local_ds.weeks("trades") == [W1, W2]
    assert local_ds.weeks("candles") == [W2]
    df = local_ds.read_all("trades", ["NHL"], [W2])
    assert len(df) == 3 and set(df["week"]) == {W2} and set(df["sport"]) == {"NHL"}


def test_latest_markets_prefers_settled_copy(local_ds):
    m = latest_markets(local_ds, ["NHL"])
    assert m.loc["A", "result"] == "yes" and m.loc["B", "result"] == "no"


def test_memo_computes_once_per_file_version(local_ds):
    calls = []
    part = local_ds.find("trades", ["NHL"], [W1])[0]

    def fn(df):
        calls.append(1)
        return pd.DataFrame({"n": [len(df)]})

    assert local_ds.memo("count", part, fn).iloc[0, 0] == 2
    assert local_ds.memo("count", part, fn).iloc[0, 0] == 2
    assert len(calls) == 1


class FakeS3:
    def __init__(self, objects):
        self.objects, self.downloads = objects, []

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        outer = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k, "ETag": f'"{etag}"'} for k, (etag, _) in outer.objects.items()
                                    if k.startswith(Prefix)]}
        return P()

    def download_file(self, bucket, key, dest):
        self.downloads.append(key)
        self.objects[key][1].to_parquet(dest, index=False)


def test_s3_dataset_caches_by_etag(tmp_path):
    key = "pma/sport=NHL/table=markets/week=2026-12-07/part-0.parquet"
    s3 = FakeS3({key: ("v1", markets_df([("A", "G", "A wins", "yes")]))})
    ds = Dataset("s3", data_dir=tmp_path, bucket="b", prefix="pma", s3=s3)
    part = ds.find("markets")[0]
    assert ds.read(part)["ticker"].tolist() == ["A"]
    ds.read(part)
    assert len(s3.downloads) == 1  # second read comes from the cache
    s3.objects[key] = ("v2", markets_df([("B", "G", "B wins", "no")]))
    ds2 = Dataset("s3", data_dir=tmp_path, bucket="b", prefix="pma", s3=s3)
    assert ds2.read(ds2.find("markets")[0])["ticker"].tolist() == ["B"]  # new ETag: downloaded again
    assert len(s3.downloads) == 2


# ---------- market checks ----------

def test_band5_edges():
    assert edge.band5(pd.Series([1, 5, 6, 50, 51, 96, 99])).tolist() == [0, 0, 1, 9, 10, 19, 19]
    assert edge.band_label(0) == "1-5¢" and edge.band_label(19) == "96-99¢"


def test_wilson_and_weighted_median():
    lo, hi = edge.wilson(50, 100)
    assert lo == pytest.approx(0.4038, abs=1e-3) and hi == pytest.approx(0.5962, abs=1e-3)
    assert edge.weighted_median(pd.Series([1, 2, 10]), pd.Series([5, 1, 1])) == 1


def test_calibration_counts_each_market_once_per_band():
    trades = pd.DataFrame({
        "ticker": ["A", "A", "B", "C"], "price": [61, 62, 58, 9], "contracts": [10.0, 30.0, 10.0, 5.0],
        "taker_yes": [True, False, True, True],
    })
    bands = edge.trade_bands(trades)
    cal = edge.calibration(bands, pd.Series({"A": "yes", "B": "no", "C": "no"})).set_index("band")
    assert cal.loc["61-65¢", "markets"] == 1 and cal.loc["61-65¢", "win_rate"] == 1.0
    assert cal.loc["61-65¢", "avg_price"] == pytest.approx((61 * 10 + 62 * 30) / 40 / 100)
    assert cal.loc["56-60¢", "wins"] == 0 and cal.loc["6-10¢", "edge"] == pytest.approx(-0.09)


def test_spread_hist_skips_one_sided_minutes():
    c = pd.DataFrame({"bid_c": [0.59, 0.60, None, 0.5], "ask_c": [0.61, 0.63, 0.7, 0.5]})
    h = edge.spread_hist(c)
    assert h["minutes"].sum() == 2 and sorted(h["spread"]) == [2, 3]


def test_sport_report_end_to_end(local_ds):
    markets = latest_markets(local_ds, ["NHL"])
    r = edge.sport_report(local_ds, "NHL", W2, markets)
    assert r["this_week"]["trades"] == 3 and r["this_week"]["contracts"] == 14.0
    assert r["prior_avg_contracts"] == 20.0 and r["weeks_stored"] == 2
    cal = {c["band"]: c for c in r["calibration_all"]}
    assert cal["56-60¢"]["wins"] == 1 and cal["36-40¢"]["wins"] == 0
    assert r["movers"][0]["ticker"] in ("A", "B") and r["most_traded"][0]["ticker"] == "A"
    md = edge.to_markdown([r])
    assert "## NHL, week of 2026-12-07" in md and "A wins (G1)" in md


# ---------- portfolio ----------

def test_normalize_fills_reads_both_spellings():
    raw = [
        {"fill_id": "1", "market_ticker": "KXNHLGAME-X-A", "created_time": "2026-12-07T01:00:00Z",
         "side": "yes", "action": "buy", "yes_price_dollars": "0.6100", "count_fp": "10.00", "fee_cost": "0.17",
         "is_taker": True},
        {"trade_id": "t", "order_id": "o", "ticker": "KXNHLGAME-X-B", "created_time": "2026-12-07T02:00:00Z",
         "side": "no", "action": "sell", "no_price": 45, "count": 4, "is_taker": False},
        {"fill_id": "1", "market_ticker": "KXNHLGAME-X-A", "created_time": "2026-12-07T01:00:00Z",
         "side": "yes", "action": "buy", "yes_price_dollars": "0.6100", "count_fp": "10.00"},  # duplicate
    ]
    f = portfolio.normalize_fills(raw)
    assert f["fill_id"].tolist() == ["1", "t-o"]
    assert f["price"].tolist() == [61.0, 45.0] and f["contracts"].tolist() == [10.0, 4.0]
    assert f["fee"].tolist() == [0.17, 0.0]


def fills_df(rows):
    df = pd.DataFrame(rows, columns=portfolio.FILL_COLUMNS)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df


MARKETS = {
    "KXNHLGAME-G-WIN": {"result": "yes", "title": "Win wins", "event_ticker": "KXNHLGAME-G"},
    "KXNHLGAME-G-LOSE": {"result": "no", "title": "Lose wins", "event_ticker": "KXNHLGAME-G"},
    "KXNHLGAME-H-OPEN": {"result": "", "title": "Open wins", "yes_bid_dollars": "0.40", "yes_ask_dollars": "0.44"},
    "KXNBAGAME-I-FLAT": {"result": "yes", "title": "Flat wins"},
}


def test_build_bets_pnl_for_won_lost_closed_and_open():
    f = fills_df([
        ("1", "KXNHLGAME-G-WIN", "2026-12-07T01:00Z", "yes", "buy", 60, 10.0, 0.17, True),
        ("2", "KXNHLGAME-G-WIN", "2026-12-07T02:00Z", "yes", "sell", 80, 4.0, 0.0, False),
        ("3", "KXNHLGAME-G-LOSE", "2026-12-07T01:00Z", "yes", "buy", 40, 5.0, 0.0, False),
        ("4", "KXNHLGAME-H-OPEN", "2026-12-08T01:00Z", "no", "buy", 55, 10.0, 0.0, False),
        ("5", "KXNBAGAME-I-FLAT", "2026-11-30T01:00Z", "yes", "buy", 50, 2.0, 0.0, False),
        ("6", "KXNBAGAME-I-FLAT", "2026-11-30T02:00Z", "yes", "sell", 70, 2.0, 0.0, False),
    ])
    bets = portfolio.build_bets(f, MARKETS.__getitem__, {"KXNHLGAME": "NHL", "KXNBAGAME": "NBA"}).set_index("ticker")
    win = bets.loc["KXNHLGAME-G-WIN"]
    assert win["contracts"] == 6 and win["cost"] == pytest.approx(6.0 - 3.2 + 0.17)
    assert win["status"] == "won" and win["pnl"] == pytest.approx(6 - 2.97)
    assert bets.loc["KXNHLGAME-G-LOSE", "pnl"] == pytest.approx(-2.0)
    flat = bets.loc["KXNBAGAME-I-FLAT"]
    assert flat["status"] == "closed" and flat["pnl"] == pytest.approx(0.4) and flat["sport"] == "NBA"
    opn = bets.loc["KXNHLGAME-H-OPEN"]
    assert opn["status"] == "open" and opn["mark"] == pytest.approx(0.58)  # NO side of a 42¢ mid
    assert opn["unrealized"] == pytest.approx(10 * 0.58 - 5.5) and opn["pick"] == "NO: Open wins"
    assert opn["week"] == W2 and flat["week"] == W1

    s = portfolio.summarize(bets.reset_index()).set_index("sport")
    assert s.loc["NHL", "settled"] == 2 and s.loc["NHL", "wins"] == 1
    assert s.loc["NHL", "pnl"] == pytest.approx(3.03 - 2.0)


def test_execution_measures_cents_worse_on_the_fills_side():
    f = fills_df([
        ("1", "T", "2026-12-07T01:00Z", "yes", "buy", 62, 10.0, 0, True),
        ("2", "T", "2026-12-07T01:01Z", "no", "buy", 41, 10.0, 0, False),
        ("3", "T", "2026-12-07T03:00Z", "yes", "sell", 58, 10.0, 0, True),  # no trades nearby
    ])
    trades = pd.DataFrame({"ticker": ["T", "T"], "ts": [ts("2026-12-07 01:02"), ts("2026-12-07 01:03")],
                           "price": [60, 60], "contracts": [5.0, 5.0]})
    ex = portfolio.execution(f, trades).set_index("fill_id")
    assert ex.loc["1", "worse_by"] == pytest.approx(2.0)  # paid 62 vs 60
    assert ex.loc["2", "market"] == pytest.approx(40.0) and ex.loc["2", "worse_by"] == pytest.approx(1.0)
    assert "3" not in ex.index


def test_signer_signs_timestamp_method_and_path():
    key = Ed25519PrivateKey.generate()
    h = portfolio.KalshiSigner("key-id", key)("GET", "/trade-api/v2/portfolio/fills?limit=5")
    msg = (h["KALSHI-ACCESS-TIMESTAMP"] + "GET" + "/trade-api/v2/portfolio/fills").encode()
    key.public_key().verify(base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]), msg)  # raises if wrong
    assert h["KALSHI-ACCESS-KEY"] == "key-id"


def test_client_signs_full_api_path_and_sync_merges(tmp_path):
    seen = []

    def auth(method, path):
        seen.append((method, path))
        return {"X": "1"}

    def handler(path, params):
        assert params["limit"] == portfolio.FILLS_PAGE
        if path == "/historical/fills":
            return {"fills": [{"fill_id": "h1", "ticker": "T", "created_time": "2026-10-01T00:00:00Z",
                               "side": "yes", "action": "buy", "yes_price": 50, "count": 1}]}
        return {"fills": [{"fill_id": "l1", "ticker": "T", "created_time": "2026-12-07T00:00:00Z",
                           "side": "yes", "action": "buy", "yes_price_dollars": "0.55", "count_fp": "2"}]}

    client, _ = fake_client(handler, auth=auth)
    path = tmp_path / "fills.parquet"
    assert portfolio.sync(client, path) == (2, 2)
    assert seen[0] == ("GET", "/trade-api/v2/historical/fills")
    assert portfolio.sync(client, path) == (0, 2)  # same fills again: nothing new
    assert sorted(pd.read_parquet(path)["fill_id"]) == ["h1", "l1"]


def test_market_lookup_falls_back_to_historical_and_caches_settled(tmp_path):
    def handler(path, params):
        if path == "/markets/OLD":
            return FakeResponse(404)
        return {"market": {"ticker": path.rsplit("/", 1)[-1], "result": "yes"}}

    client, calls = fake_client(handler)
    get = portfolio.market_lookup(client, tmp_path / "m.json")
    assert get("OLD")["result"] == "yes"
    assert [p for p, _ in calls] == ["/markets/OLD", "/historical/markets/OLD"]
    get("OLD")
    assert len(calls) == 2  # cached


def test_sample_fills_file_is_valid():
    f = portfolio.load_sample()
    assert list(f.columns) == portfolio.FILL_COLUMNS and len(f) >= 10
    assert f["fill_id"].is_unique and f["side"].isin(["yes", "no"]).all()
    assert f["price"].between(1, 99).all() and (f["contracts"] > 0).all()


def test_report_renders(tmp_path):
    f = fills_df([("1", "KXNHLGAME-G-WIN", "2026-12-07T01:00Z", "yes", "buy", 60, 10.0, 0.17, True)])
    bets = portfolio.build_bets(f, MARKETS.__getitem__, {"KXNHLGAME": "NHL"})
    md, data = portfolio.report(bets, W2, portfolio.execution(f, pd.DataFrame()))
    assert "Bets this week (1)" in md and data["total"][0]["wins"] == 1


def test_stats_counts_rows_per_sport_and_table(local_ds):
    from pma.dataset import stats, stats_table

    st = stats(local_ds).set_index("table")
    assert st.loc["trades", "rows"] == 5 and st.loc["trades", "files"] == 2
    assert st.loc["markets", "rows"] == 4 and st.loc["candles", "rows"] == 3
    assert str(st.loc["trades", "first_week"]) == "2026-11-30"
    md = stats_table(stats(local_ds), markdown=True)
    assert "| NHL | 5 | 3 | 4 | 2026-11-30 to 2026-12-07 | 2 |" in md and "**Total**" in md
