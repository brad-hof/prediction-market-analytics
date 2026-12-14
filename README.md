# Automated Prediction Market Analytics Engine

A data pipeline for Kalshi sports prediction markets. It pulls the history of trades and 1-minute candlesticks for game-winner markets, keeps the history up to date every week, and stores it in AWS S3 as Parquet files that analysis agents can read.

> **Status:** early development. Extract, clean, load, the backfill, the weekly GitHub Actions schedule and the analysis agents are built.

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
   Claude Code agents (.claude/skills/*/SKILL.md) ──► weekly report
```

- **Weekly ETL:** a GitHub Actions job ([`.github/workflows/weekly.yml`](.github/workflows/weekly.yml)) runs every Monday at 08:00 UTC and processes the last complete Monday–Sunday week (UTC). Each trade is stored under the week of its own timestamp, so re-running a week rewrites the same file and never duplicates data.
- **API limits:** requests are spaced about 0.1 s apart. When Kalshi answers "too many requests" (HTTP 429), the client keeps backing off for up to 10 minutes instead of failing the week; server errors still stop after 8 tries. Kalshi moves older data to separate `/historical` endpoints at a cutoff that advances daily, so each week asks only the endpoint(s) that can hold its trades.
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

Long weeks print a progress line every 2 minutes. Each run prints one line per sport (rows kept and dropped per table) and a final summary. Raw JSON is kept in `data/raw/` and the Parquet files in `data/clean/`, both git-ignored.

Kalshi's market-data endpoints are public, so no Kalshi API key is needed.

## Scheduled run (GitHub Actions)

The workflow signs in to AWS with GitHub's OIDC token, so no AWS keys are stored in GitHub. It needs:

1. **In AWS:** an IAM OIDC identity provider for `token.actions.githubusercontent.com` (audience `sts.amazonaws.com`) and a role whose trust policy accepts only this repository's `main` branch. The `sub` claim for repositories created after 15 July 2026 includes numeric IDs, e.g. `repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/main`; GitHub shows the exact prefix at `GET /repos/{owner}/{repo}/actions/oidc/customization/sub`. The role's only permissions are `s3:PutObject` and `s3:GetObject` (to confirm the upload) on `arn:aws:s3:::<bucket>/pma/*`.
2. **In GitHub** (Settings → Secrets and variables → Actions): `AWS_ROLE_ARN` (the role) and `PMA_BUCKET` (the bucket name).

It runs the tests first, then `pma.weekly`. It can also be started by hand from the Actions tab, with an optional week and list of sports. If any sport fails, the run is marked failed and GitHub emails the repository owner; re-running the same week is safe.

## Weekly analysis agents

Two Claude Code agents with custom `SKILL.md` files read the S3 dataset each week: a **portfolio tracker** (your Kalshi fills, read with a read-only API key: P/L, record, open positions and execution against nearby market prices) and a **market-edge analyst** (calibration by price band with 95% intervals, volume, spreads and the week's biggest moves). In Claude Code, `/weekly-report` runs both and writes a summary to `reports/<week>/`. The numbers come from tested code in `pma/`; the agents run it and explain the results. See [agents/README.md](agents/README.md).

```bash
uv run python -m pma.edge --week 2026-12-07                       # market checks, no AI needed
uv run python -m pma.portfolio report --week 2026-12-07 --sample  # portfolio report on the sample fills
```

## Project layout

```
pma/          the pipeline code
config/       sports.yaml: which Kalshi series to pull and when each sport is in season
tests/        unit tests
.claude/      Claude Code skills (SKILL.md) and agents for the weekly analysis
agents/       how the agents work, and a template for private skills
examples/     made-up sample fills for trying the portfolio report
.github/      the weekly GitHub Actions workflow
```

## Verification

`pma.verify` checks the rebuilt history against an earlier, independently written pull of the same Kalshi data. For every market it compares the number of trades and the total contracts over the time both sources cover, and writes a report listing any market that differs. Point it at the earlier files with `config/verify_sources.local.yaml` (copy the `.example` file).

