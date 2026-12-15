# Market-edge report, week of 2026-12-07

Written by the `market-edge-analyst` agent from `pma.edge` output (`market-edge.data.md`), using every week stored in S3 up to 2026-12-07. MLB has no data this week (its season ended in October), so it is left out.

**How to read the calibration:** each settled market counts once in every 5¢ band it traded in, at any point in its life, in-game included. "Edge" is the win rate minus the average price, **before fees**, per market (not per dollar). A band is called mispriced only when its average price falls outside the 95% interval for its win rate. Each game has two markets, so a low band and its mirror (for example 6-10¢ and 91-95¢) are two views of the same games and are not counted as separate evidence. Kalshi's taker fee is about 7 × p × (1 − p) cents per contract: about 0.2¢ near 2¢ or 98¢, 0.5¢ near 8¢ or 93¢, and 1.75¢ at 50¢.

**The pattern in every sport is the same:** cheap YES contracts (longshots) won more often than their price, and expensive ones (favorites) won less often. The gaps are several times larger than the fee at the tails and shrink to within noise, or below the fee, in the middle.

**Does this hold up in practice? Mostly no.** These numbers average every trade a market made inside a price band. A losing market tends to sit at 1–2¢ near the end and trade a lot there, while a winner that only dips briefly trades near the top of the band. That pulls the band's average price below what a buyer could really have paid, so the "edge" looks bigger than it is. Favorites show the same effect in reverse. Separate tests outside this repo bought at one real price per market (the first trade at each level) and found no usable edge. Read the calibration as a description of where trading happened, not as a strategy.

## ATP

- **Calibration (69 weeks):** the price falls outside the interval in 1-20¢ (+1.2 to +4.0 pts) and in 41-50¢ and 56-99¢ (−1.4 to −5.3 pts). 21-40¢ and 51-55¢ are within noise. The largest is 91-95¢: −5.3 pts against a fee of about 0.5¢, mirrored by 6-10¢ at +4.0 pts. In 41-50¢ the gap (−1.5 pts) is smaller than the ~1.7¢ fee there.
- **This week:** 125,075 trades and 17.5M contracts in only 30 markets, 89.8% below the 8-week average. The tour season is over: October and early November had 150–279 markets a week, and the weeks of 11-23 and 11-30 have no ATP markets at all. Takers bought YES in 73.0% of contracts.
- **Spreads:** usually 1¢ at every price, but this week 5–8¢ for mid prices (31-60¢), the clearest sign of a thin end-of-season market.
- **Moves:** the biggest ranges are full reversals. Moise Kouame (26DEC09KOUBAS) traded as low as 2¢ and won; Pierluigi Basile in the same match traded at 98¢ and lost. Most-traded markets (up to 1.6M contracts) are the same few players across several matches.

## ATP Challenger

- **Calibration (48 weeks, about 13–15K markets per band, the largest sample):** outside the interval in 1-20¢ (+1.0 to +2.8 pts) and 41-99¢ (−0.9 to −3.5 pts). 21-40¢ is within noise. The tails are smaller than in the main tour: 91-95¢ is −3.5 pts (fee about 0.5¢) and 1-5¢ is +2.8 pts (fee about 0.2¢). In 41-60¢ the gaps (−0.9 to −1.3 pts) are below the ~1.7¢ fee.
- **This week:** 2.6M trades, 259.7M contracts ($126.6M) in 575 markets, 12.1% below the 8-week average, which includes a heavy stretch in mid-November (390–420M contracts a week). Takers bought YES in 70.3% of contracts.
- **Spreads:** 1¢ at every price this week, at or below the all-time medians (1–2¢).
- **Moves:** seven of the ten biggest ranges traded the full 1–99¢ range. Elmer Moller (26DEC10MOLPIE) and Nikolai Barsukov (26DEC07BARREC) both traded at 1¢ and won.

## NBA

- **Calibration (63 weeks):** outside the interval in 1-25¢ (+2.2 to +4.6 pts) and 61-99¢ (−2.0 to −5.7 pts); 26-60¢ is within noise. The largest gaps are on favorites: 86-90¢ at −5.7 pts and 81-85¢ at −5.2 pts (fees about 0.7¢ and 1.0¢), mirrored by 11-15¢ at +4.6 pts.
- **This week:** 1.8M trades, 297.7M contracts ($133.9M) in 136 markets, 12.2% below the 8-week average. Every week from 10-19 to 11-30 had 313–435M contracts. Takers bought YES in 70.9% of contracts.
- **Spreads:** 1–2¢ at every price, the same as usual.
- **Moves:** Utah vs Los Angeles L (26DEC10UTALAL) and Minnesota vs Sacramento (26DEC10MINSAC) both traded the full 1–99¢ range; Utah and Sacramento both traded at 1¢ and won. The most-traded market was San Antonio at Boston (26DEC11SASBOS): 22.3M contracts on San Antonio, which went from 60¢ to a loss.

## NCAAB

- **Calibration (32 weeks, from 2025-10-27):** outside the interval in 1-25¢ (+1.2 to +3.5 pts) and 56-99¢ (−1.9 to −4.1 pts); 26-55¢ is within noise. 96-99¢ is −4.1 pts (fee about 0.1¢), mirrored by 1-5¢ at +3.5 pts.
- **This week:** 2.2M trades, 275.7M contracts ($117.1M) in 634 markets, 77.8% above the 8-week average. That comparison is inflated by the season start: the weeks of 10-12 to 10-26 had almost no trading (285 to 2.4M contracts). Takers bought YES in 72.9% of contracts.
- **Spreads:** the widest of any sport: 3–4¢ for mid prices (21-70¢) this week, against 2–3¢ all-time.
- **Moves:** NC St. at Tennessee (26DEC06NCSTTENN) and Lipscomb vs Eastern Kentucky (26DEC13LIPEKY) traded 1–99¢; NC St. and Eastern Kentucky both traded at 1¢ and won. The most-traded market was Texas vs Miami (FL) (26DEC12MIATEX): 6.2M contracts on Texas, which traded as low as 3¢ and won.

## NFL

- **Calibration (67 weeks; 620–930 markets per band, so the intervals are wider):** the largest gaps of any sport. Outside the interval in 1-30¢ (+4.0 to +5.0 pts) and 61-99¢ (−3.6 to −7.2 pts); 31-60¢ is within noise. 71-75¢ is −7.2 pts against a fee of about 1.4¢, and 76-80¢ is −6.5 pts.
- **This week:** 1.7M trades, 341.7M contracts ($141.0M) in 74 markets, 14.7% below the 8-week average. That average includes Thanksgiving week (11-23: 649.4M contracts). Takers bought YES in 73.6% of contracts.
- **Spreads:** 1¢ at every price, all-time and this week.
- **Moves:** the biggest ranges are late swings in close games. In Tampa Bay at Baltimore (26DEC13TBBAL), Tampa Bay traded as low as 6¢ and won. The most-traded market was Dallas at Seattle (26DEC07DALSEA): 45.1M contracts on Dallas, which never traded above 42¢ and lost.

## NHL

- **Calibration (60 weeks):** outside the interval in 1-15¢ (+3.2 to +4.1 pts) and 56-99¢ (−1.7 to −4.1 pts); 16-55¢ is within noise. 86-90¢ is −4.1 pts (fee about 0.7¢), mirrored by 1-5¢ at +4.1 pts.
- **This week:** 557,470 trades, 50.5M contracts ($23.7M) in 118 markets, 13.4% above the 8-week average and the most trades of the last nine weeks. Takers bought YES in 77.3% of contracts, the highest share of any sport.
- **Spreads:** 1¢ at every price this week, against 2¢ all-time for mid prices; the early-season weeks of 10-12 to 10-26 had medians of 3–4¢.
- **Moves:** Pittsburgh at Tampa Bay (26DEC12PITTB): Pittsburgh traded as low as 3¢ and won. The most-traded markets were the two Los Angeles vs San Jose games (26DEC09SJLA and 26DEC11LASJ, up to 3.2M contracts).

## Data notes

- No private add-on checks are set up (no `.claude/skills/private-*` folder), so there is no `private-edge.md` this week.
- The calibration covers every trade, including in-game prices near 1¢ and 99¢ once a game is nearly decided. That is why the biggest-range markets above, which traded at 1–3¢ and then won, show up in the 1-5¢ band.
