---
name: market-edge
description: Weekly market-edge analysis of Kalshi sports game-winner markets from the S3 dataset. Runs pma.edge (calibration by price band with 95% intervals, volume trend, bid/ask spreads, biggest moves, most-traded markets) and writes reports/<week>/market-edge.md, plus any private add-on checks. Use for "where are the markets mispriced", weekly market analysis, or as part of /weekly-report.
---

# Market-edge analysis

General, public checks on how Kalshi sports markets priced outcomes. Every number comes from
`pma.edge`; your job is to run it, judge what is real and what is noise, and explain it.

## Inputs

- **Week:** a Monday, `YYYY-MM-DD`. If none is given, use the newest week in the dataset.
- **Sports:** optional; by default every sport with trades stored that week.

## Steps

1. **Check the data is there:** `uv run python -m pma.dataset status --week <WEEK>`
   - An AWS credentials error means the sign-in expired: tell the user to run
     `aws login --remote --profile edge`, then stop.
   - A sport listed as `missing` was out of season or the weekly job failed for it. Say which.
2. **Build the numbers:** `uv run python -m pma.edge --week <WEEK>` (add `--sports ...` if asked).
   The first run downloads the history once (it is cached in `data/cache/`), so it can take a few minutes.
3. **Read** `reports/<WEEK>/market-edge.data.md` (and the `.json` for exact values).
4. **Write** `reports/<WEEK>/market-edge.md`, one section per sport, at most about 300 words each:
   - **Calibration:** name the price bands where the average price falls *outside* the 95% interval
     for the win rate. Those are the gaps the data supports; the rest are within noise.
     Compare each one with Kalshi's taker fee, which is about 7 × p × (1 − p) cents per contract at
     price p (1.75¢ at 50¢, 0.63¢ at 10¢ or 90¢): an edge smaller than the fee isn't usable by a taker.
     Each game has two markets (YES on one team is close to NO on the other), so a band and its mirror
     (for example 6-10¢ and 91-95¢) are two views of the same evidence. Don't count them twice.
   - **This week:** volume against the 8-week average, who was buying (taker YES share) and any
     unusual weeks in the trend table.
   - **Spreads:** where trading is cheapest or most expensive, and whether this week differed from usual.
   - **Moves:** what the biggest ranges and most-traded markets have in common (they are usually
     in-game swings; say so only if the first/last prices and results support it).
5. **Private add-on:** if any `.claude/skills/private-*/SKILL.md` exists, read it and follow it after
   the general checks. Put its results only in `reports/<WEEK>/private-edge.md`, never in
   `market-edge.md` or any file that is committed or shared.

## Rules

- Use only numbers from the report files. Don't invent values or extra statistics.
- "Edge" in the data is the win rate minus the average price, before fees and per market, not per
  dollar. Say "before fees" when you quote it.
- Don't call a pattern real if its interval includes the price.
- Describe the market; don't give betting advice.
- Right after the overall summary, say that the calibration gaps mostly don't hold up in practice: each
  market's price in a band is the average of all its trades there, and losing markets trade heavily near
  1-2¢ at the end (winning favorites near 98-99¢), which pulls the average away from a price a buyer could
  really have paid. Tests that bought at one real price per market found no usable edge. Treat the
  calibration as a description of where trading happened, not as a strategy.
