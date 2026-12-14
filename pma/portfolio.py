"""Portfolio tracking: your Kalshi fills turned into bets, P/L and execution quality.

Fills come from your own account through a read-only Kalshi API key, or from the made-up
sample in examples/ so the report can be tried without a key. Your fills are saved only in
data/portfolio/ (git-ignored) and never uploaded.

    uv run python -m pma.portfolio sync                          # download new fills (needs the key)
    uv run python -m pma.portfolio report --week 2026-12-07      # report from the saved fills
    uv run python -m pma.portfolio report --week 2026-12-07 --sample

The key is read from two settings in .env: KALSHI_KEY_ID (the key's ID) and
KALSHI_PRIVATE_KEY_PATH (the path to its .pem file, kept outside the repo).

A bet is everything you did in one market on one side (YES or NO). Its cost includes fees, and
it belongs to the week of its first fill. Execution compares each fill with the average price
of all trades in the same market within 5 minutes of it, from the stored dataset.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import logging
import math
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from pma import config
from pma.kalshi import KalshiClient, parse_ts

REPO = Path(__file__).resolve().parent.parent
FILLS_PATH = Path("data/portfolio/fills.parquet")
MARKETS_CACHE = Path("data/portfolio/markets.json")
SAMPLE_PATH = REPO / "examples" / "sample_fills.csv"
FILL_COLUMNS = ["fill_id", "ticker", "ts", "side", "action", "price", "contracts", "fee", "is_taker"]
FILLS_PAGE = 200  # Kalshi's largest page for fills
EXECUTION_WINDOW = dt.timedelta(minutes=5)


# ---------- signed requests ----------

class KalshiSigner:
    """Headers for Kalshi's API-key authentication: the key signs timestamp + method + path."""

    def __init__(self, key_id: str, private_key):
        self.key_id, self.key = key_id, private_key

    @classmethod
    def from_env(cls) -> KalshiSigner:
        from cryptography.hazmat.primitives import serialization

        key_id = os.environ.get("KALSHI_KEY_ID")
        key_path = os.environ.get("KALSHI_PRIVATE_KEY_PATH")
        if not key_id or not key_path:
            raise RuntimeError("Set KALSHI_KEY_ID and KALSHI_PRIVATE_KEY_PATH in .env (see .env.example)")
        with open(os.path.expanduser(key_path), "rb") as f:
            return cls(key_id, serialization.load_pem_private_key(f.read(), password=None))

    def __call__(self, method: str, path: str) -> dict[str, str]:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        ts = str(int(time.time() * 1000))
        msg = (ts + method + path.split("?", 1)[0]).encode()
        if isinstance(self.key, Ed25519PrivateKey):
            sig = self.key.sign(msg)
        else:  # RSA
            sig = self.key.sign(
                msg,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(),
            "KALSHI-ACCESS-TIMESTAMP": ts,
        }


# ---------- fills ----------

def _num(d: dict, name: str) -> float | None:
    for key in (f"{name}_dollars", f"{name}_fp", name):
        v = d.get(key)
        if v not in (None, ""):
            return float(v)
    return None


def _cents(d: dict, name: str) -> float | None:
    """A price in cents, whether Kalshi sent it as dollars ('0.5600') or cents (56)."""
    if d.get(f"{name}_dollars") not in (None, ""):
        return float(d[f"{name}_dollars"]) * 100
    v = d.get(name)
    if v in (None, ""):
        return None
    return float(v) * 100 if isinstance(v, str) and "." in v else float(v)


def normalize_fills(raw: list[dict]) -> pd.DataFrame:
    """Kalshi fill JSON (live or historical spelling) -> one row per fill, FILL_COLUMNS."""
    rows = []
    for f in raw:
        side = f.get("side")
        rows.append({
            "fill_id": f.get("fill_id") or f"{f.get('trade_id')}-{f.get('order_id')}",
            "ticker": f.get("market_ticker") or f.get("ticker"),
            "ts": parse_ts(f["created_time"]),
            "side": side,
            "action": f.get("action"),
            "price": _cents(f, "yes_price" if side == "yes" else "no_price"),
            "contracts": _num(f, "count"),
            "fee": float(f.get("fee_cost") or 0),
            "is_taker": f.get("is_taker"),
        })
    df = pd.DataFrame(rows, columns=FILL_COLUMNS)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df.drop_duplicates("fill_id").sort_values("ts").reset_index(drop=True)


def fetch_fills(client: KalshiClient, min_ts: int | None = None) -> list[dict]:
    """Every fill since min_ts, from the historical and the live endpoint."""
    params = {"min_ts": min_ts} if min_ts else {}
    out = []
    for path in ("/historical/fills", "/portfolio/fills"):
        out += list(client.paginate(path, "fills", params, page_size=FILLS_PAGE))
    return out


def sync(client: KalshiClient, path: Path = FILLS_PATH) -> tuple[int, int]:
    """Download fills newer than the saved ones (with a 7-day overlap) and merge them in.
    Returns (new fills, total fills)."""
    old = pd.read_parquet(path) if path.exists() else pd.DataFrame(columns=FILL_COLUMNS)
    since = None
    if not old.empty:
        since = int((old["ts"].max() - pd.Timedelta(days=7)).timestamp())
    new = normalize_fills(fetch_fills(client, since))
    merged = pd.concat([old, new], ignore_index=True) if not old.empty else new
    merged = merged.drop_duplicates("fill_id", keep="last").sort_values("ts").reset_index(drop=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    merged.to_parquet(tmp, index=False)
    tmp.replace(path)
    return len(merged) - len(old), len(merged)


def load_sample(path: Path = SAMPLE_PATH) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df[FILL_COLUMNS]


# ---------- markets (public data) ----------

def market_lookup(client: KalshiClient, cache_path: Path = MARKETS_CACHE) -> Callable[[str], dict]:
    """ticker -> Kalshi's market JSON (live endpoint, then historical). Settled markets are cached."""
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    def get(ticker: str) -> dict:
        if ticker in cache:
            return cache[ticker]
        body = client.get(f"/markets/{ticker}", allow_404=True) or client.get(
            f"/historical/markets/{ticker}", allow_404=True
        )
        m = (body or {}).get("market") or {}
        if m.get("result") in ("yes", "no"):
            cache[ticker] = m
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache))
        return m

    return get


def sport_of(ticker: str, series_to_sport: dict[str, str]) -> str:
    series = ticker.split("-", 1)[0]
    return series_to_sport.get(series, series)


# ---------- bets ----------

def build_bets(fills: pd.DataFrame, lookup: Callable[[str], dict], series_to_sport: dict[str, str]) -> pd.DataFrame:
    """One row per market and side: contracts held, cost with fees, average price, result, P/L,
    and for open positions the value at Kalshi's current price."""
    if fills.empty:
        return pd.DataFrame()
    f = fills.assign(
        signed=fills["contracts"].where(fills["action"] == "buy", -fills["contracts"]),
        value=fills["price"] / 100 * fills["contracts"],
    )
    f["value"] = f["value"].where(f["action"] == "buy", -f["value"])
    g = f.groupby(["ticker", "side"], as_index=False).agg(
        first_ts=("ts", "min"), fills=("fill_id", "size"), contracts=("signed", "sum"),
        net_value=("value", "sum"), fees=("fee", "sum"),
    )
    rows = []
    for r in g.itertuples(index=False):
        m = lookup(r.ticker)
        qty = round(r.contracts, 6)
        cost = r.net_value + r.fees
        result = m.get("result") if m.get("result") in ("yes", "no") else None
        if abs(qty) < 1e-9:
            status, pnl, mark = "closed", -cost, None
        elif result:
            status = "won" if result == r.side else "lost"
            pnl, mark = (qty if status == "won" else 0.0) - cost, None
        else:
            status, pnl = "open", None
            yes = _mid(m)
            mark = None if yes is None else (yes if r.side == "yes" else 1 - yes)
        title = m.get("title") or r.ticker
        rows.append({
            "ticker": r.ticker, "side": r.side, "sport": sport_of(r.ticker, series_to_sport),
            "pick": title if r.side == "yes" else f"NO: {title}",
            "game": (m.get("event_ticker") or r.ticker.rsplit("-", 1)[0]).split("-", 1)[-1],
            "first_ts": r.first_ts, "week": (r.first_ts.date() - dt.timedelta(days=r.first_ts.weekday())),
            "fills": r.fills, "contracts": qty, "cost": cost, "fees": r.fees,
            "avg_price": cost / qty if qty > 1e-9 else math.nan,  # dollars per contract, fees in
            "status": status, "pnl": pnl,
            "mark": mark, "unrealized": None if mark is None else qty * mark - cost,
        })
    return pd.DataFrame(rows).sort_values("first_ts").reset_index(drop=True)


def _mid(m: dict) -> float | None:
    bid, ask = _num(m, "yes_bid"), _num(m, "yes_ask")
    if bid is not None and ask is not None and ask > 0 and (bid > 1 or ask > 1):
        bid, ask = bid / 100, ask / 100  # cents
    if bid is not None and ask is not None and 0 < bid < ask:
        return (bid + ask) / 2
    last = _num(m, "last_price")
    if last is None:
        return None
    return last / 100 if last > 1 else last


def summarize(bets: pd.DataFrame, by: str | None = "sport") -> pd.DataFrame:
    """Bets, record, cost, P/L, ROI and win rate against the average price paid, for settled bets."""
    settled = bets[bets["status"].isin(["won", "lost"])]
    groups = settled.groupby(by) if by else [("all", settled)]
    rows = []
    for key, g in groups:
        wins, n = int((g["status"] == "won").sum()), len(g)
        cost, contracts = float(g["cost"].sum()), float(g["contracts"].sum())
        pnl = float(g["pnl"].sum())
        avg = cost / contracts if contracts else math.nan
        rows.append({
            by or "group": key, "settled": n, "wins": wins, "losses": n - wins,
            "win_rate": wins / n if n else math.nan, "avg_price": avg,
            "edge": (wins / n - avg) if n and contracts else math.nan,
            "cost": cost, "pnl": pnl, "roi": pnl / cost if cost else math.nan,
        })
    return pd.DataFrame(rows)


# ---------- execution against the market ----------

def execution(fills: pd.DataFrame, trades: pd.DataFrame, window: dt.timedelta = EXECUTION_WINDOW) -> pd.DataFrame:
    """Per fill: the market's average price (contracts-weighted, on the fill's side) within
    `window` of it, and how many cents worse the fill was (positive = paid more / sold for less)."""
    rows = []
    by_ticker = {t: g.sort_values("ts") for t, g in trades.groupby("ticker")} if not trades.empty else {}
    for f in fills.itertuples(index=False):
        g = by_ticker.get(f.ticker)
        if g is None:
            continue
        near = g[(g["ts"] >= f.ts - window) & (g["ts"] <= f.ts + window)]
        if near.empty or near["contracts"].sum() <= 0:
            continue
        yes = float((near["price"].astype(float) * near["contracts"]).sum() / near["contracts"].sum())
        market = yes if f.side == "yes" else 100 - yes
        worse = f.price - market if f.action == "buy" else market - f.price
        rows.append({"fill_id": f.fill_id, "ticker": f.ticker, "side": f.side, "action": f.action,
                     "price": f.price, "market": market, "worse_by": worse,
                     "contracts": f.contracts, "is_taker": f.is_taker})
    return pd.DataFrame(rows)


# ---------- report ----------

def _money(x) -> str:
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def _pct(x, signed: bool = False) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x * 100:+.1f}" if signed else f"{x * 100:.1f}%"


def report(bets: pd.DataFrame, week: dt.date, exec_rows: pd.DataFrame | None, note: str = "") -> tuple[str, dict]:
    this = bets[bets["week"] == week] if not bets.empty else bets
    upto = bets[bets["week"] <= week] if not bets.empty else bets
    week_sum = summarize(this) if not this.empty else pd.DataFrame()
    all_sum = summarize(upto) if not upto.empty else pd.DataFrame()
    total = summarize(upto, None) if not upto.empty else pd.DataFrame()
    trend = []
    if not upto.empty:
        for w, g in upto.groupby("week"):
            settled = g[g["status"].isin(["won", "lost", "closed"])]
            trend.append({"week": str(w), "bets": len(g), "cost": float(g["cost"].sum()),
                          "pnl": float(settled["pnl"].sum())})
        trend = trend[-8:]
    open_pos = upto[upto["status"] == "open"] if not upto.empty else upto

    md = [f"## Portfolio, week of {week}", ""]
    if note:
        md += [note, ""]
    md += [f"### Bets this week ({len(this)})", "",
           "| First fill (UTC) | Sport | Pick | Game | Contracts | Avg price | Cost | Result | P/L |",
           "|---|---|---|---|---:|---:|---:|---|---:|"]
    for b in this.itertuples(index=False):
        avg = "-" if math.isnan(b.avg_price) else f"{b.avg_price * 100:.1f}¢"
        md.append(f"| {b.first_ts:%a %m-%d %H:%M} | {b.sport} | {b.pick} | {b.game} | {b.contracts:,.0f} | {avg} | "
                  f"{_money(b.cost)} | {b.status} | {_money(b.pnl)} |")
    for title, s in (("This week by sport (settled bets)", week_sum),
                     ("All time by sport (settled bets, through this week)", all_sum)):
        md += ["", f"### {title}", "",
               "| Sport | Settled | W-L | Win % | Avg price | Win % minus price | Cost | P/L | ROI |",
               "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
        for r in s.to_dict("records"):
            md.append(f"| {r['sport']} | {r['settled']} | {r['wins']}-{r['losses']} | {_pct(r['win_rate'])} | "
                      f"{r['avg_price'] * 100:.1f}¢ | {_pct(r['edge'], True)} | {_money(r['cost'])} | "
                      f"{_money(r['pnl'])} | {_pct(r['roi'], True)}% |")
    if not total.empty:
        t = total.iloc[0]
        md += ["", (f"**All sports, all time:** {t['settled']} settled bets, {t['wins']}-{t['losses']}, "
                    f"cost {_money(t['cost'])}, P/L {_money(t['pnl'])}, ROI {_pct(t['roi'], True)}%.")]
    md += ["", "### Weekly P/L (by week of first fill)", "", "| Week | Bets | Cost | P/L |", "|---|---:|---:|---:|"]
    md += [f"| {r['week']} | {r['bets']} | {_money(r['cost'])} | {_money(r['pnl'])} |" for r in trend]
    md += ["", f"### Open positions ({len(open_pos)})", ""]
    if not open_pos.empty:
        md += ["| Pick | Game | Contracts | Avg price | Now | Unrealized |", "|---|---|---:|---:|---:|---:|"]
        for b in open_pos.itertuples(index=False):
            now = "-" if b.mark is None or (isinstance(b.mark, float) and math.isnan(b.mark)) else f"{b.mark * 100:.0f}¢"
            md.append(f"| {b.pick} | {b.game} | {b.contracts:,.0f} | {b.avg_price * 100:.1f}¢ | {now} | "
                      f"{_money(b.unrealized)} |")
    md += ["", "### Execution against the market (fills this week, ±5 min)", ""]
    ex_summary = {}
    if exec_rows is None:
        md.append("Skipped: no market data for this week.")
    elif exec_rows.empty:
        md.append("No fills this week in markets the dataset covers.")
    else:
        w = exec_rows["contracts"]
        avg = float((exec_rows["worse_by"] * w).sum() / w.sum())
        taker = exec_rows[exec_rows["is_taker"].fillna(False).astype(bool)]
        ex_summary = {"fills": len(exec_rows), "avg_worse_by_cents": avg,
                      "taker_share": len(taker) / len(exec_rows)}
        md.append(f"{len(exec_rows)} fills compared. Contracts-weighted, fills were {avg:+.2f}¢ "
                  f"{'worse' if avg > 0 else 'better'} than the market's average price nearby "
                  f"({ex_summary['taker_share'] * 100:.0f}% of fills were taker fills). "
                  "Your own fills are part of the market average.")
    data = {
        "week": str(week), "bets_this_week": _records(this), "by_sport_week": _records(week_sum),
        "by_sport_all": _records(all_sum), "total": _records(total), "weekly": trend,
        "open": _records(open_pos), "execution": ex_summary,
    }
    return "\n".join(md) + "\n", data


def _records(df: pd.DataFrame) -> list[dict]:
    if df.empty:
        return []
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[c]) or c == "week":
            out[c] = out[c].astype(str)
    return json.loads(out.to_json(orient="records"))


def market_trades(fills: pd.DataFrame, week: dt.date, sports: dict[str, str], local: bool) -> pd.DataFrame | None:
    """Stored trades for the markets you traded this week, or None if the dataset can't be read."""
    from botocore.exceptions import BotoCoreError, ClientError

    from pma.dataset import Dataset

    try:
        ds = Dataset("local" if local else "s3")
        wanted = {sport_of(t, sports) for t in fills["ticker"]}
        frames = []
        for p in ds.find("trades", wanted, [week]):
            t = ds.read(p, ["ticker", "ts", "price", "contracts"])
            frames.append(t[t["ticker"].isin(set(fills["ticker"]))])
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    except (BotoCoreError, ClientError, RuntimeError, OSError) as e:
        # no AWS sign-in, no bucket setting or no local files: the rest of the report still works
        print(f"(execution check skipped: {e})", file=sys.stderr)
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync", help="download new fills from your Kalshi account")
    rp = sub.add_parser("report", help="weekly portfolio report")
    rp.add_argument("--week", type=dt.date.fromisoformat, help="Monday of the week (default: last complete week)")
    rp.add_argument("--sample", action="store_true", help="use examples/sample_fills.csv instead of your fills")
    rp.add_argument("--local", action="store_true", help="read market data from data/clean instead of S3")
    rp.add_argument("--out-dir", type=Path, default=Path("reports"))
    a = ap.parse_args(argv)
    config.load_dotenv()
    logging.getLogger("pma.kalshi").setLevel(logging.ERROR)  # retries are routine; errors still show
    cfg = config.load()
    series_to_sport = {s.series: s.name for s in cfg.sports.values()}

    if a.cmd == "sync":
        new, total = sync(KalshiClient(auth=KalshiSigner.from_env()))
        print(f"{new} new fills; {total} saved in {FILLS_PATH}")
        return 0

    from pma.weekly import last_complete_week

    week = a.week or last_complete_week(dt.datetime.now(dt.UTC).date())
    if week.weekday() != 0:
        ap.error(f"--week {week} is not a Monday")
    if a.sample:
        fills, note = load_sample(), "**Sample data:** made-up fills on real markets, from examples/sample_fills.csv."
    elif FILLS_PATH.exists():
        fills, note = pd.read_parquet(FILLS_PATH), ""
    else:
        ap.error("no saved fills: run `python -m pma.portfolio sync` first (or use --sample)")
    lookup = market_lookup(KalshiClient(), MARKETS_CACHE.with_name("markets_sample.json") if a.sample else MARKETS_CACHE)
    bets = build_bets(fills, lookup, series_to_sport)
    start = pd.Timestamp(week, tz="UTC")
    week_fills = fills[(fills["ts"] >= start) & (fills["ts"] < start + pd.Timedelta(days=7))]
    trades = market_trades(week_fills, week, series_to_sport, a.local) if not week_fills.empty else pd.DataFrame()
    exec_rows = execution(week_fills, trades) if trades is not None else None
    md, data = report(bets, week, exec_rows, note)
    folder = a.out_dir / str(week)
    folder.mkdir(parents=True, exist_ok=True)
    name = "portfolio-sample" if a.sample else "portfolio"
    (folder / f"{name}.data.md").write_text(md)
    (folder / f"{name}.data.json").write_text(json.dumps(data, indent=1, default=str))
    print(md)
    print(f"(saved {folder / (name + '.data.md')} and .json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
