---
name: portfolio-tracking
description: Weekly tracking of the user's Kalshi sports bets. Syncs fills with the read-only API key, builds the week's P/L, record, all-time results by sport, open positions and execution quality with pma.portfolio, then writes reports/<week>/portfolio.md. Use for "how did my bets do", weekly P/L, or as part of /weekly-report.
---

# Portfolio tracking

Turns the user's Kalshi fills into a short weekly portfolio report. Every number comes from
`pma.portfolio`; your job is to run it, check it and explain it.

## Inputs

- **Week:** a Monday, `YYYY-MM-DD`. If none is given, use the last complete Monday–Sunday week (UTC).
- **Sample mode:** use `--sample` when asked for the sample, or when there are no saved fills and no
  key is set up. Sample mode uses made-up fills on real markets (`examples/sample_fills.csv`).

## Steps

1. **Sync fills** (skip in sample mode):
   `uv run python -m pma.portfolio sync`
   - If it says `KALSHI_KEY_ID` or `KALSHI_PRIVATE_KEY_PATH` is missing, stop and tell the user to
     add both to `.env` (see `.env.example`). Offer sample mode instead.
   - If Kalshi refuses the key (HTTP 401/403), say so and stop.
2. **Build the numbers:**
   `uv run python -m pma.portfolio report --week <WEEK>` (add `--sample` in sample mode)
   - If it prints `execution check skipped` with an AWS error, the rest is still valid. Tell the user
     that `aws login --remote --profile edge` enables the execution section.
3. **Read** `reports/<WEEK>/portfolio.data.md` (or `portfolio-sample.data.md`), and the `.json` beside
   it if you need exact values.
4. **Write** `reports/<WEEK>/portfolio.md` (sample mode: `portfolio-sample.md`), at most about 400 words:
   - **Headline:** 3 bullets: the week's P/L and record, all-time P/L and ROI, open exposure.
   - **What drove the week:** the largest wins and losses, by pick and game.
   - **Price paid vs results:** win % against the average price paid, by sport. With fewer than about
     30 settled bets in a sport, say the sample is too small to tell skill from luck.
   - **Execution:** the cents per contract paid above or below nearby market prices, what that costs
     in dollars (cents × contracts), and the taker share.
   - **Open positions:** what is still riding and its current value.
   - **Data notes:** anything odd in the numbers (a missing week, markets without results, closed-out bets).

## Rules

- Use only numbers from the report files. Don't estimate, round differently or invent values.
- Never open, print or copy `.env`, the `.pem` key or `data/portfolio/`. The CLI reads them.
- The user's portfolio is private: reports stay in `reports/` (git-ignored). Never add them to git,
  S3 or any public file.
- Describe results; don't give betting advice.
- In sample mode, say clearly at the top that the data is made up.
