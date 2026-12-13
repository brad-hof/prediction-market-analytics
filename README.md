# Automated Prediction Market Analytics Engine

A data pipeline for Kalshi sports prediction markets. It pulls the history of trades and 1-minute candlesticks for game-winner markets, keeps the history up to date every week, and stores it in AWS S3 as Parquet files that analysis agents can read.

> **Status:** early development. Extract, clean and load work for a single week; scheduling, the full backfill and the agents come next.

## Sports covered

| Sport | Kalshi series |
|---|---|
| NBA | `KXNBAGAME` |
| NHL | `KXNHLGAME` |
| NFL | `KXNFLGAME` |
| MLB | `KXMLBGAME` |
| NCAA men's basketball | `KXNCAAMBGAME` |
| ATP tennis | `KXATPMATCH` |
| ATP Challenger tennis | `KXATPCHALLENGERMATCH` |

History starts on 2025-04-16.

## How it works

```
Kalshi REST API ──► extract   (rate-limited, retries, pagination)
                      │ raw JSON
                      ▼
                    transform (Pandas: types, UTC timestamps, prices in cents, de-dupe on trade_id)
                      │
                      ▼
                    load      (Parquet, one file per sport × table × week)
                      │
                      ▼
   s3://<bucket>/pma/sport=NBA/table=trades/week=2026-12-07/part-0.parquet
                      │
                      ▼
   Claude Code agents (agents/*/SKILL.md) ──► weekly report
```

- **Weekly ETL:** a GitHub Actions job runs once a week and processes the last complete Monday–Sunday week (UTC). Each trade is stored under the week of its own timestamp, so re-running a week rewrites the same file and never duplicates data.
- **Backfill:** a one-off command that re-pulls the full history through the API. It runs locally because it takes longer than a GitHub Actions job is allowed to run.
- **Storage:** the S3 bucket has versioning, server-side encryption and access logging turned on. The `sport=/table=/week=` folder layout lets Pandas, DuckDB and Athena read a whole folder as one table.

## Data schema

**trades**

| Column | Type | Meaning |
|---|---|---|
| `trade_id` | string | Kalshi's unique trade ID (used to remove duplicates) |
| `ticker` | string | Kalshi market ticker |
| `ts` | timestamp (UTC) | When the trade happened |
| `price` | uint8 | YES price in cents (1–99) |
| `contracts` | float | Number of contracts traded |
| `taker_yes` | bool | True if the taker bought YES |

**candles** (1-minute)

| Column | Type | Meaning |
|---|---|---|
| `ticker` | string | Kalshi market ticker |
| `ts` | timestamp (UTC) | End of the minute |
| `bid_o`, `bid_h`, `bid_l`, `bid_c` | float | Best YES bid: open, high, low, close |
| `ask_o`, `ask_h`, `ask_l`, `ask_c` | float | Best YES ask: open, high, low, close |
| `volume` | float | Contracts traded in the minute |
| `open_interest` | float | Contracts outstanding at the end of the minute |

Bid and ask are in dollars (0.01 to 0.99), empty when that side of the book was empty. Kalshi skips minutes where nothing changed.

**markets** (one row per market open during the week, as it looked when the week was pulled)

| Column | Type | Meaning |
|---|---|---|
| `ticker`, `event_ticker` | string | The market and the game it belongs to |
| `title`, `yes_sub_title` | string | What YES means, e.g. "Denver wins" |
| `status`, `result` | string | Market state; `yes` / `no` once settled |
| `open_time`, `close_time`, `settlement_ts` | timestamp (UTC) | Market lifecycle |
| `volume` | float | Total contracts traded in the market so far |

## Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                 # create the virtual environment and install dependencies
cp .env.example .env    # then fill in your bucket name and AWS profile
uv run pytest           # run the tests
```

Run the pipeline:

```bash
uv run python -m pma.weekly                                   # last complete week, every in-season sport
uv run python -m pma.weekly --week 2026-11-30 --sports NBA    # one sport and week
uv run python -m pma.weekly --week 2026-11-30 --sports NBA --from-raw --no-upload   # reuse saved raw JSON, no S3
```

Rebuild the full history (run on your own machine; it takes hours):

```bash
caffeinate -i uv run python -m pma.backfill pull --sports NBA   # API -> local Parquet, one week at a time
uv run python -m pma.backfill upload                             # local Parquet -> S3, skipping identical files
uv run python -m pma.verify --sports NBA                         # compare against an earlier pull (see below)
```

`pull` records each finished week, so re-running the same command resumes where it stopped. Download and upload are separate steps, so a long download never fails because cloud credentials expired.

Each run prints one line per sport (rows kept and dropped per table) and a final summary. Raw JSON is kept in `data/raw/` and the Parquet files in `data/clean/`, both git-ignored.

Kalshi's market-data endpoints are public, so no Kalshi API key is needed.

## Project layout

```
pma/          the pipeline code
config/       sports.yaml: which Kalshi series to pull and when each sport is in season
tests/        unit tests
agents/       Claude Code agent skills (SKILL.md) for weekly analysis
.github/      the weekly GitHub Actions workflow
```

## Verification

`pma.verify` checks the rebuilt history against an earlier, independently written pull of the same Kalshi data. For every market it compares the number of trades and the total contracts over the time both sources cover, and writes a report listing any market that differs. Point it at the earlier files with `config/verify_sources.local.yaml` (copy the `.example` file).

