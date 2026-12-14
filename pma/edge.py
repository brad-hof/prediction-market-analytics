"""General market checks for one week, per sport: the numbers behind the market-edge agent.

- **Calibration:** do markets that trade at X cents win X% of the time? Counted per market (all
  trades in one market share one outcome, so each market counts once per price band), with a
  95% Wilson interval. "Edge" is the win rate minus the average price, before fees.
- **Volume:** trades, contracts and dollar volume this week against the previous 8 weeks.
- **Spreads:** the bid/ask spread in each 1-minute candle that had both sides quoted.
- **Biggest moves and most-traded markets** this week.

All-time numbers use every stored week up to the chosen one. Per-week summaries are cached
(see pma.dataset), so only new weeks are read.

    uv run python -m pma.edge --week 2026-12-07                 # every sport with data that week
    uv run python -m pma.edge --week 2026-12-07 --sports NHL --local
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from pma import config
from pma.dataset import Dataset, latest_markets

TREND_WEEKS = 8


# ---------- per-week summaries (cached) ----------

def band5(cents: pd.Series) -> pd.Series:
    """5-cent price bands: 1-5 -> 0, 6-10 -> 1, ... 96-99 -> 19."""
    return ((cents.astype(int) - 1) // 5).clip(0, 19)


def band_label(b: int, width: int = 5) -> str:
    lo = b * width + 1
    return f"{lo}-{min(lo + width - 1, 99)}¢"


def trade_bands(trades: pd.DataFrame) -> pd.DataFrame:
    """Per market and 5-cent band: trades, contracts, cents (price x contracts), YES-taker contracts."""
    if trades.empty:
        return pd.DataFrame(columns=["ticker", "band", "trades", "contracts", "cents", "taker_yes"])
    df = trades.assign(
        band=band5(trades["price"]),
        cents=trades["price"].astype(float) * trades["contracts"],
        taker_yes=trades["contracts"].where(trades["taker_yes"], 0.0),
    )
    return (
        df.groupby(["ticker", "band"], as_index=False)
        .agg(trades=("price", "size"), contracts=("contracts", "sum"), cents=("cents", "sum"),
             taker_yes=("taker_yes", "sum"))
    )


def spread_hist(candles: pd.DataFrame) -> pd.DataFrame:
    """Minutes per (10-cent mid-price band, spread in cents), for candles quoted on both sides."""
    both = candles.dropna(subset=["bid_c", "ask_c"])
    both = both[both["ask_c"] > both["bid_c"]]
    if both.empty:
        return pd.DataFrame(columns=["band", "spread", "minutes"])
    mid = (both["bid_c"] + both["ask_c"]) * 50
    out = pd.DataFrame({
        "band": ((mid.round().astype(int) - 1) // 10).clip(0, 9),
        "spread": ((both["ask_c"] - both["bid_c"]) * 100).round().astype(int),
    })
    return out.groupby(["band", "spread"], as_index=False).size().rename(columns={"size": "minutes"})


# ---------- statistics ----------

def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (math.nan, math.nan)
    p = wins / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (center - half, center + half)


def weighted_median(values: pd.Series, weights: pd.Series) -> float:
    if weights.sum() <= 0:
        return math.nan
    order = np.argsort(values.to_numpy())
    v, w = values.to_numpy()[order], weights.to_numpy()[order]
    return float(v[np.searchsorted(np.cumsum(w), w.sum() / 2)])


def calibration(bands: pd.DataFrame, results: pd.Series) -> pd.DataFrame:
    """Per 5-cent band: settled markets, wins, win rate, average price, edge, 95% interval.

    `bands` is trade_bands() output (possibly many weeks), `results` maps ticker -> yes/no."""
    per_market = bands.groupby(["ticker", "band"], as_index=False)[["contracts", "cents"]].sum()
    per_market = per_market[per_market["contracts"] > 0]
    per_market["result"] = per_market["ticker"].map(results)
    per_market = per_market[per_market["result"].isin(["yes", "no"])]
    per_market["vwap"] = per_market["cents"] / per_market["contracts"] / 100
    per_market["won"] = per_market["result"] == "yes"
    rows = []
    for band, g in per_market.groupby("band"):
        n, wins = len(g), int(g["won"].sum())
        lo, hi = wilson(wins, n)
        avg = float(g["vwap"].mean())
        rows.append({
            "band": band_label(int(band)), "markets": n, "wins": wins, "win_rate": wins / n,
            "avg_price": avg, "edge": wins / n - avg, "ci_low": lo, "ci_high": hi,
            "contracts": float(g["contracts"].sum()),
        })
    return pd.DataFrame(rows)


# ---------- one sport ----------

def market_name(m: pd.Series | None, ticker: str) -> str:
    if m is None or not isinstance(m.get("title"), str):
        return ticker
    game = str(m.get("event_ticker") or "").split("-", 1)[-1]
    return f"{m['title']} ({game})" if game else m["title"]


def sport_report(ds: Dataset, sport: str, week: dt.date, markets: pd.DataFrame) -> dict:
    weeks = [w for w in ds.weeks("trades", [sport]) if w <= week]
    bands_by_week = {
        p.week: ds.memo("trade_bands", p, trade_bands, ["ticker", "price", "contracts", "taker_yes"])
        for p in ds.find("trades", [sport], weeks)
    }
    spreads_by_week = {
        p.week: ds.memo("spread_hist", p, spread_hist, ["bid_c", "ask_c"])
        for p in ds.find("candles", [sport], weeks)
    }
    results = markets["result"] if not markets.empty else pd.Series(dtype=str)

    def totals(w: dt.date) -> dict:
        b = bands_by_week.get(w)
        if b is None or b.empty:
            return {"week": str(w), "trades": 0, "contracts": 0.0, "dollars": 0.0, "markets": 0,
                    "taker_yes_share": math.nan, "median_spread": math.nan}
        s = spreads_by_week.get(w)
        return {
            "week": str(w), "trades": int(b["trades"].sum()), "contracts": float(b["contracts"].sum()),
            "dollars": float(b["cents"].sum() / 100), "markets": int(b["ticker"].nunique()),
            "taker_yes_share": float(b["taker_yes"].sum() / b["contracts"].sum()),
            "median_spread": weighted_median(s["spread"], s["minutes"]) if s is not None and not s.empty else math.nan,
        }

    trend = [totals(w) for w in weeks[-(TREND_WEEKS + 1):]]
    this = trend[-1] if trend and trend[-1]["week"] == str(week) else totals(week)
    prior = [t for t in trend if t["week"] != str(week)][-TREND_WEEKS:]
    prior_avg = float(np.mean([t["contracts"] for t in prior])) if prior else math.nan

    all_bands = pd.concat(bands_by_week.values(), ignore_index=True) if bands_by_week else pd.DataFrame()
    calib = calibration(all_bands, results) if not all_bands.empty else pd.DataFrame()
    week_calib = calibration(bands_by_week[week], results) if week in bands_by_week else pd.DataFrame()

    spreads = []
    all_spreads = pd.concat(spreads_by_week.values(), ignore_index=True) if spreads_by_week else pd.DataFrame()
    week_spreads = spreads_by_week.get(week, pd.DataFrame())
    if not all_spreads.empty:
        for band, g in all_spreads.groupby("band"):
            wk = week_spreads[week_spreads["band"] == band] if not week_spreads.empty else week_spreads
            spreads.append({
                "mid": band_label(int(band), 10),
                "median_all": weighted_median(g["spread"], g["minutes"]),
                "median_week": weighted_median(wk["spread"], wk["minutes"]) if not wk.empty else math.nan,
                "minutes_week": int(wk["minutes"].sum()) if not wk.empty else 0,
            })

    movers, top = [], []
    part = ds.find("trades", [sport], [week])
    if part:
        t = ds.read(part[0], ["ticker", "ts", "price", "contracts"]).sort_values("ts")
        if not t.empty:
            g = t.groupby("ticker")
            per = pd.DataFrame({
                "first": g["price"].first(), "last": g["price"].last(), "low": g["price"].min(),
                "high": g["price"].max(), "contracts": g["contracts"].sum(), "trades": g.size(),
            })
            per["range"] = per["high"].astype(int) - per["low"].astype(int)

            def row(ticker: str, r: pd.Series) -> dict:
                m = markets.loc[ticker] if ticker in markets.index else None
                res = m["result"] if m is not None and m["result"] in ("yes", "no") else "open"
                return {"market": market_name(m, ticker), "ticker": ticker, "first": int(r["first"]),
                        "last": int(r["last"]), "low": int(r["low"]), "high": int(r["high"]),
                        "contracts": float(r["contracts"]), "trades": int(r["trades"]), "result": res}

            movers = [row(k, r) for k, r in per.sort_values("range", ascending=False).head(10).iterrows()]
            top = [row(k, r) for k, r in per.sort_values("contracts", ascending=False).head(10).iterrows()]

    return {
        "sport": sport, "week": str(week), "weeks_stored": len(weeks),
        "first_week": str(weeks[0]) if weeks else None,
        "this_week": this, "prior_avg_contracts": prior_avg, "trend": trend,
        "calibration_all": calib.to_dict("records"), "calibration_week": week_calib.to_dict("records"),
        "spreads": spreads, "movers": movers, "most_traded": top,
    }


# ---------- output ----------

def _n(x: float) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(x) >= size:
            return f"{x / size:.1f}{unit}"
    return f"{x:,.0f}"


def _pct(x: float, signed: bool = False) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x * 100:+.1f}" if signed else f"{x * 100:.1f}%"


def _cents(x: float) -> str:
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.0f}¢"


def to_markdown(reports: list[dict]) -> str:
    out = []
    for r in reports:
        w = r["this_week"]
        change = (w["contracts"] / r["prior_avg_contracts"] - 1) if r["prior_avg_contracts"] else math.nan
        out += [
            f"## {r['sport']}, week of {r['week']}",
            "",
            f"- This week: {w['trades']:,} trades, {_n(w['contracts'])} contracts (${_n(w['dollars'])}) "
            f"in {w['markets']} markets. Takers bought YES in {_pct(w['taker_yes_share'])} of contracts. "
            f"Median spread {_cents(w['median_spread'])}." if w["trades"] else "- No trades stored this week.",
            f"- Contracts vs the previous {TREND_WEEKS}-week average: {_pct(change, signed=True)}%."
            if not math.isnan(change) else f"- No earlier weeks to compare (first stored week {r['first_week']}).",
            f"- History used: {r['weeks_stored']} weeks from {r['first_week']}.",
            "",
            "### Calibration, all stored weeks (each settled market counted once per price band)",
            "",
            "| Price band | Markets | Won | Avg price | Edge (pts) | 95% interval for win % |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for c in r["calibration_all"]:
            out.append(
                f"| {c['band']} | {c['markets']:,} | {_pct(c['win_rate'])} | {c['avg_price'] * 100:.1f}¢ | "
                f"{_pct(c['edge'], True)} | {_pct(c['ci_low'])} to {_pct(c['ci_high'])} |"
            )
        out += ["", "### Spreads (minutes quoted on both sides)", "",
                "| Mid price | Median spread, all weeks | This week | Minutes this week |", "|---|---:|---:|---:|"]
        for s in r["spreads"]:
            out.append(f"| {s['mid']} | {_cents(s['median_all'])} | {_cents(s['median_week'])} | "
                       f"{s['minutes_week']:,} |")
        out += ["", "### Weekly trend", "", "| Week | Trades | Contracts | Markets | Median spread |",
                "|---|---:|---:|---:|---:|"]
        for t in r["trend"]:
            out.append(f"| {t['week']} | {t['trades']:,} | {_n(t['contracts'])} | {t['markets']} | "
                       f"{_cents(t['median_spread'])} |")
        for title, rows in (("Biggest price ranges this week", r["movers"]),
                            ("Most traded this week", r["most_traded"])):
            out += ["", f"### {title}", "", "| Market | First → last | Low–high | Contracts | Result |",
                    "|---|---|---|---:|---|"]
            for m in rows:
                out.append(f"| {m['market']} | {m['first']}¢ → {m['last']}¢ | {m['low']}–{m['high']}¢ | "
                           f"{_n(m['contracts'])} | {m['result']} |")
        out.append("")
    return "\n".join(out)


def _clean(o):
    """JSON-safe: NaN becomes null."""
    if isinstance(o, float) and math.isnan(o):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    if isinstance(o, np.generic):
        return _clean(o.item())
    return o


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--week", type=dt.date.fromisoformat, help="Monday of the week (default: newest stored)")
    ap.add_argument("--sports", nargs="*", help="default: every sport with trades that week")
    ap.add_argument("--local", action="store_true", help="read data/clean instead of S3")
    ap.add_argument("--out-dir", type=Path, default=Path("reports"))
    a = ap.parse_args(argv)
    config.load_dotenv()
    ds = Dataset("local" if a.local else "s3")
    week = a.week or max(ds.weeks("trades"), default=None)
    if week is None:
        ap.error("no trades stored yet")
    if week.weekday() != 0:
        ap.error(f"--week {week} is not a Monday")
    sports = a.sports or [s for s in ds.sports() if ds.find("trades", [s], [week])]
    if not sports:
        ap.error(f"no sport has trades stored for the week of {week}")

    markets = latest_markets(ds, sports)
    reports = [sport_report(ds, s, week, markets[markets["sport"] == s] if not markets.empty else markets)
               for s in sports]
    md = to_markdown(reports)
    folder = a.out_dir / str(week)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "market-edge.data.md").write_text(md)
    (folder / "market-edge.data.json").write_text(json.dumps(_clean(reports), indent=1))
    print(md)
    print(f"(saved {folder / 'market-edge.data.md'} and .json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
