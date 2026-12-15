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

In S3 as of the week of 2026-12-07: **327.2 million trades and 73.1 million 1-minute candles, about 400 million rows** in 8.2 GB of Parquet.

| Sport | Trades | Candles (1-min) | Market rows | Weeks covered | Weeks | Parquet size |
|---|---:|---:|---:|---|---:|---:|
| ATP | 36,662,612 | 8,554,800 | 13,756 | 2025-06-16 to 2026-12-07 | 69 | 0.95 GB |
| ATP Challenger | 70,073,114 | 8,767,553 | 27,890 | 2026-01-12 to 2026-12-07 | 48 | 1.65 GB |
| MLB | 54,894,064 | 11,493,180 | 12,374 | 2025-04-14 to 2026-10-26 | 81 | 1.44 GB |
| NBA | 61,258,443 | 8,892,043 | 5,686 | 2025-04-14 to 2026-12-07 | 63 | 1.52 GB |
| NCAAB | 43,806,229 | 17,398,633 | 19,268 | 2025-10-27 to 2026-12-07 | 32 | 1.13 GB |
| NFL | 45,820,403 | 9,893,115 | 4,114 | 2025-05-19 to 2026-12-07 | 70 | 1.08 GB |
| NHL | 14,721,228 | 8,057,504 | 6,542 | 2025-04-14 to 2026-12-07 | 60 | 0.42 GB |
| **Total** | **327,236,093** | **73,056,828** | 89,630 | 2025-04-14 to 2026-12-07 | | 8.19 GB |

A week is stored only if the sport had markets open that week, so off-season weeks have no files. Counts come from `uv run python -m pma.dataset stats`, which reads only each Parquet file's footer. "Market rows" counts a market once for every week it was open.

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

[`examples/market-edge-example.md`](examples/market-edge-example.md) is a real report from the market-edge analyst for the week of 2026-12-07, using the full history in S3. The agent ran `pma.edge`, checked which patterns fall outside their 95% intervals, compared them with Kalshi's fee and wrote it up per sport.

In every sport the same pattern holds over the full history: longshots win more often than their price says and favorites less often. For example, NBA markets trading at 86-90¢ won 82.3% of the time (95% interval 80.7% to 83.8%), and NFL markets at 1-5¢ won 7.5% (5.7% to 9.8%) against an average price of 2.5¢. Most of this gap comes from how prices are averaged within a band rather than from a mispricing you could trade; the report explains why.

## Verification

`pma.verify` checks the rebuilt history against an earlier, independently written pull of the same Kalshi data. For every market it compares the number of trades and the total contracts over the time both sources cover, and writes a report listing any market that differs. Point it at the earlier files with `config/verify_sources.local.yaml` (copy the `.example` file).

Results for the full backfill (2026-12-15), over the time both sources cover:

| Sport | Shared markets | Identical | Trades, earlier pull | Trades, backfill | Markets only in the backfill |
|---|---:|---:|---:|---:|---:|
| ATP | 10,329 | 10,325 | 35,079,073 | 35,079,363 | 3 |
| ATP Challenger | 21,337 | 21,326 | 53,705,054 | 53,705,938 | 0 |
| MLB | 9,382 | 9,382 | 54,894,064 | 54,894,064 | 0 |
| NBA | 2,902 | 2,902 | 45,153,317 | 46,290,896 | 136 |
| NCAAB | 12,231 | 12,197 | 34,515,049 | 34,520,784 | 12 |
| NFL | 864 | 864 | 33,545,924 | 35,257,814 | 196 |
| NHL | 3,799 | 3,788 | 12,165,952 | 12,165,967 | 0 |

- **Nothing is missing:** no market in the earlier pull is absent from the backfill, and in every market that differs the backfill has *more* trades, never fewer.
- **Markets only in the backfill** are ones the earlier pulls left out: NFL preseason games, some NBA preseason and playoff games, and markets that opened after an earlier pull ended.
- **Differing markets:** for NCAAB, ATP and ATP Challenger they are games from early November 2026 that were still trading when the earlier pulls stopped. For NHL, 11 of 3,799 markets have 1–4 extra trades each (15 trades in total) that the earlier pull missed.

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

This is a personal project, not affiliated with or endorsed by Kalshi. Nothing here is financial or betting advice. The repository contains no raw Kalshi market data, only summary statistics in the example report: it shows how the dataset is built from Kalshi's public API, and anyone running it pulls the data themselves.
