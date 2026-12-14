# Automated Prediction Market Analytics Engine

A data pipeline and analysis setup for Kalshi sports prediction markets. It rebuilds the full history of trades and 1-minute candlesticks for game-winner markets from Kalshi's REST API, adds each new week automatically, and stores everything in AWS S3 as week-partitioned Parquet. Claude Code agents with custom `SKILL.md` files then read the dataset for weekly portfolio tracking and market-edge analysis.

- **Backfill:** every trade and candle since 2025-04-16, re-pulled through the API and checked market by market against an independent earlier pull.
- **Weekly ETL:** GitHub Actions pulls the last complete week every Monday, cleans it with Pandas, writes Parquet and appends it to S3. Sign-in uses OIDC, so no AWS keys are stored.
- **Storage:** S3 with versioning, encryption and access logging; every upload is checked with SHA-256.
- **Agents:** `/weekly-report` in Claude Code runs a portfolio tracker and a market-edge analyst. The numbers come from tested Python, and the agents explain them.

## How it works

```mermaid
flowchart LR
    K["Kalshi REST API<br/>trades · candles · markets"] --> E["extract<br/>rate limit · retries · pagination"]
    E -->|raw JSON| T["transform<br/>Pandas: types, UTC, cents,<br/>de-dupe on trade_id"]
    T --> L["load<br/>zstd Parquet,<br/>SHA-256 checked upload"]
    L --> S[("AWS S3<br/>sport= / table= / week=<br/>versioned · encrypted · logged")]
    GA["GitHub Actions<br/>Mondays 08:00 UTC · OIDC"] -. weekly .-> E
    BF["Backfill on a Mac<br/>2025-04-16 to present"] -. once .-> E
    S --> P["portfolio-tracker<br/>agent"]
    S --> M["market-edge-analyst<br/>agent"]
    P --> R["/weekly-report<br/>summary + two reports"]
    M --> R
```

- **Weekly ETL:** a GitHub Actions job ([`.github/workflows/weekly.yml`](.github/workflows/weekly.yml)) runs every Monday at 08:00 UTC and processes the last complete Monday–Sunday week (UTC). Each trade is stored under the week of its own timestamp, so re-running a week rewrites the same file and never duplicates data.
- **API limits:** requests are spaced about 0.1 s apart. When Kalshi answers "too many requests" (HTTP 429), the client keeps backing off for up to 10 minutes instead of failing the week; server errors still stop after 8 tries. Kalshi moves older data to separate `/historical` endpoints at a cutoff that advances daily, so each week asks only the endpoint(s) that can hold its trades.
- **Backfill:** a one-off command that re-pulls the full history through the API. It runs locally because it takes longer than a GitHub Actions job is allowed to run.
- **Storage:** the S3 bucket has versioning, server-side encryption and access logging turned on. The `sport=/table=/week=` folder layout lets Pandas, DuckDB and Athena read a whole folder as one table.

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

## Dataset size

<!-- Filled in from `uv run python -m pma.dataset stats --markdown` once the full backfill is uploaded. -->

_The table below is filled in when the full backfill has been uploaded._

Counts come from `uv run python -m pma.dataset stats`, which reads only each Parquet file's footer. "Market rows" counts a market once for every week it was open.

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

Kalshi's market-data endpoints are public, so the pipeline needs no Kalshi API key. Only the optional portfolio tracker uses one (see [agents/README.md](agents/README.md)).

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

## Scheduled run (GitHub Actions)

The workflow signs in to AWS with GitHub's OIDC token, so no AWS keys are stored in GitHub. It needs:

1. **In AWS:** an IAM OIDC identity provider for `token.actions.githubusercontent.com` (audience `sts.amazonaws.com`) and a role whose trust policy accepts only this repository's `main` branch. The `sub` claim for repositories created after 15 July 2026 includes numeric IDs, e.g. `repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/main`; GitHub shows the exact prefix at `GET /repos/{owner}/{repo}/actions/oidc/customization/sub`. The role's only permissions are `s3:PutObject` and `s3:GetObject` (to confirm the upload) on `arn:aws:s3:::<bucket>/pma/*`.
2. **In GitHub** (Settings → Secrets and variables → Actions): `AWS_ROLE_ARN` (the role) and `PMA_BUCKET` (the bucket name).

It runs the tests first, then `pma.weekly`. It can also be started by hand from the Actions tab, with an optional week and list of sports. If any sport fails, the run is marked failed and GitHub emails the repository owner; re-running the same week is safe.

## Weekly analysis agents

Two Claude Code agents with custom `SKILL.md` files read the S3 dataset each week:

- **Portfolio tracker:** your Kalshi fills, read with a read-only API key: P/L, record, open positions, and how your fill prices compared with nearby market prices.
- **Market-edge analyst:** calibration by price band with 95% intervals, volume, spreads and the week's biggest moves.

In Claude Code, `/weekly-report` runs both and writes a summary to `reports/<week>/`. The numbers come from tested code in `pma/`; the agents run it and explain the results. See [agents/README.md](agents/README.md).

```bash
uv run python -m pma.edge --week 2026-12-07                       # market checks, no AI needed
uv run python -m pma.portfolio report --week 2026-12-07 --sample  # portfolio report on the sample fills
```

## Example output

<!-- examples/market-edge-example.md: the market-edge analyst's report from a /weekly-report run on the full history. -->

_A market-edge report written by the agent is added here when the full backfill has been uploaded._

## Verification

`pma.verify` checks the rebuilt history against an earlier, independently written pull of the same Kalshi data. For every market it compares the number of trades and the total contracts over the time both sources cover, and writes a report listing any market that differs. Point it at the earlier files with `config/verify_sources.local.yaml` (copy the `.example` file).

<!-- Results per sport go here once verify has run on the full backfill. -->

_Results are added here when the full backfill has been verified._

## Project layout

```
pma/          the pipeline and analysis code
config/       sports.yaml: which Kalshi series to pull and when each sport is in season
tests/        unit tests
.claude/      Claude Code skills (SKILL.md) and agents for the weekly analysis
agents/       how the agents work, and a template for private skills
examples/     made-up sample fills for trying the portfolio report
.github/      the weekly GitHub Actions workflow
```

## Disclaimer

This is a personal project, not affiliated with or endorsed by Kalshi. Nothing here is financial or betting advice. The repository contains no Kalshi market data: it shows how the dataset is built from Kalshi's public API, and anyone running it pulls the data themselves.
