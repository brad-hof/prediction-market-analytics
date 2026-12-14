---
name: weekly-report
description: Run the full weekly analysis after Monday's ETL lands in S3. Checks the week's data, runs the portfolio-tracker and market-edge-analyst agents in parallel, and writes reports/<week>/summary.md. Use when the user types /weekly-report, optionally with a week (YYYY-MM-DD) and "sample".
argument-hint: "[week YYYY-MM-DD] [sample]"
---

# Weekly report

Arguments: `$ARGUMENTS` (optional: a Monday `YYYY-MM-DD`; the word `sample` to use the sample portfolio).

## Steps

1. **Pick the week.** Use the date given, which must be a Monday. Otherwise run
   `uv run python -m pma.dataset status` and use the newest week stored.
2. **Check the data:** `uv run python -m pma.dataset status --week <WEEK>`. If AWS credentials have
   expired, tell the user to run `aws login --remote --profile edge` and stop.
3. **Run both agents in parallel** (one message, two Agent calls):
   - `portfolio-tracker`: "Week <WEEK>." plus "Use sample mode." if `sample` was given.
   - `market-edge-analyst`: "Week <WEEK>."
4. **Read** `reports/<WEEK>/portfolio.md` (or `portfolio-sample.md`) and `reports/<WEEK>/market-edge.md`.
5. **Write** `reports/<WEEK>/summary.md`:
   - 5–8 bullets with the week's most important facts from both reports.
   - Where they meet: for the price bands the user bet in this week, what the all-time calibration
     says about that band. Facts only, no advice.
   - Links to the two reports, and a line on any section that was skipped and why.
   - Nothing from `private-edge.md`.
6. **Tell the user** where the three files are, with the summary's bullets.

Reports are private and git-ignored. Never commit them or copy them anywhere public.
