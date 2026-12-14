# Agents

Claude Code agents with custom `SKILL.md` files that read the weekly S3 dataset and write a weekly
report: portfolio tracking and market-edge analysis. The Claude Code files live in `.claude/`,
where Claude Code finds them:

```
.claude/
  skills/
    weekly-report/SKILL.md        /weekly-report: checks the week's data, runs both agents, writes the summary
    portfolio-tracking/SKILL.md   how to build and explain the portfolio report
    market-edge/SKILL.md          how to build and explain the market checks
    private-*/SKILL.md            optional, git-ignored: your own checks (template in this folder)
  agents/
    portfolio-tracker.md          agent that follows portfolio-tracking
    market-edge-analyst.md        agent that follows market-edge (and any private-* skill)
  settings.json                   lets the agents run the pma commands; blocks reading .env and keys
```

The numbers come from code (`pma/portfolio.py`, `pma/edge.py`, `pma/dataset.py`), so they are tested
and repeatable. The agents run those commands, check what is real and what is noise, and write the
explanation.

## Running it

After the Monday ETL has run, open Claude Code in the repo and type:

```
/weekly-report                    # newest week in S3, your real portfolio
/weekly-report 2026-12-07         # a given week
/weekly-report 2026-12-07 sample  # the made-up sample portfolio (no Kalshi key needed)
```

It writes three files to `reports/<week>/` (git-ignored):

- `portfolio.md`: the week's bets, P/L and record; all-time results by sport; open positions; how
  your fill prices compared with nearby market prices.
- `market-edge.md`: per sport, calibration (do X¢ prices win X% of the time, with 95% intervals and
  Kalshi's fee for comparison), volume against the 8-week average, spreads and the biggest moves.
- `summary.md`: the main points from both, and how the price bands you bet in have done historically.

Each step can also run on its own, without Claude:

```bash
uv run python -m pma.dataset status --week 2026-12-07
uv run python -m pma.edge --week 2026-12-07
uv run python -m pma.portfolio sync
uv run python -m pma.portfolio report --week 2026-12-07           # add --sample for the sample
```

## Setup

- **AWS:** the agents read S3 with your local AWS sign-in (`aws login`). The first run downloads
  the history once into `data/cache/`; later runs fetch only new weeks.
- **Kalshi key (portfolio only):** put the key's ID and the path to its `.pem` file in `.env` as
  `KALSHI_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH`. The key only reads your fills. Fills are saved in
  `data/portfolio/` (git-ignored) and never uploaded. Without a key, use `sample`.

## Privacy

Your fills, reports and private skills stay on your machine: `data/`, `reports/` and
`.claude/skills/private-*/` are git-ignored, and `.claude/settings.json` stops the agents from
reading `.env`, key files and `data/portfolio/`.
