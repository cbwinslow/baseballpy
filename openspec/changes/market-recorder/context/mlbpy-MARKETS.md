# Market data: Kalshi and Polymarket (MLB)

Dataset reference for the prediction-market tables in the lake. Feeds Tier 5 (market valuation) and experiments EXP-503 and EXP-504. Facts marked **(verified)** were queried from the lake on 2026-11-17; facts marked **(upstream doc)** come from `baseballpy/docs/sources/kalshi.md` and `polymarket.md`; anything else is a hypothesis.

## 0. Column dictionaries (not copied here)

`baseballpy` owns the full column lists, types and upstream names. Read them there; this doc only adds what we verified and how we use the tables.

- Kalshi: [kalshi.md](../../../baseballpy/docs/sources/kalshi.md)
- Polymarket: [polymarket.md](../../../baseballpy/docs/sources/polymarket.md)
- Download rules, rate limits and storage: the same two files.

## 1. At a glance

| Item | Kalshi | Polymarket |
|---|---|---|
| What it is | CFTC-regulated exchange | Crypto prediction market |
| Game-winner family | series `KXMLBGAME` (verified) | events with slug `mlb-<away>-<home>-<date>`, market type `moneyline` (verified) |
| First game contracts | 2025-04-16 (verified) | 2024-08 (upstream doc) |
| Price resolution available | every trade (seconds) and hourly candles (verified) | hourly only (upstream doc) |
| Prices in game | yes, trading continues during the game (verified, section 4) | assumed yes; not yet checked |
| Lake path | `~/.baseballpy/processed/kalshi/<dataset>` | `~/.baseballpy/processed/polymarket/<dataset>` |

## 2. Kalshi tables

### 2.1 Table list

| Dataset | One row is | Key | Rows (verified) |
|---|---|---|---|
| `series` | a contract family | `ticker` | 189 MLB series (upstream doc) |
| `events` | one game or one season-long question | `event_ticker` | 55,197 |
| `markets` | one yes/no contract | `ticker` | 900,555 |
| `candlesticks` | one hourly period of one market | `ticker`, `end_period_ts` | 14,903,320 |
| `trades` | one fill | `trade_id` | 110,994,885 |

### 2.2 The game-winner family `KXMLBGAME` (verified)

| Fact | Value |
|---|---|
| Events (games) | 4,684 (2025: 2,203 from 2025-04-16; 2026: 2,481) |
| Markets per event | 2 (one per team; `yes_sub_title` names the team that "yes" means) |
| Markets with volume and with candles | 9,368 of 9,368 |
| Result values | `yes` 4,673, `no` 4,673, `scalar` 22 |
| `status` | every market is `finalized` |

Other families seen (events): `KXMLBINNINGWIN` and `KXMLBINNINGTOTAL` 5,004 each, `KXMLBSPREAD` and `KXMLBTOTAL` 2,521, `KXMLBRFI` 2,493, `KXMLBF5` 2,481, `KXMLBF5SPREAD` 2,480. These are not game winners; do not mix them in.

### 2.3 What `scalar` means (verified, partly inferred)

A `scalar` market settled at a fraction (for example 0.53 and 0.47 for the two teams) instead of yes or no. Two sample events are named in the lake with dates 2026-09-27 and 2026-06-25. The settlement values for each pair sum to 1. Hypothesis (untested): a game that was not played to a result. Rule until tested: drop `scalar` markets from any scoring, and record how many.

### 2.4 Columns we rely on

| Table | Column | Meaning |
|---|---|---|
| `markets` | `ticker`, `event_ticker`, `yes_sub_title` | contract id, game id, team the contract pays on |
| `markets` | `open_time`, `close_time` | trading window; `close_time` is **after** the game (about 2h to 3h after first pitch), not first pitch |
| `markets` | `expected_expiration_time` | when the game is expected to end, not start (verified on one game) |
| `markets` | `result`, `status`, `settlement_ts` | outcome (the label for scoring) |
| `markets` | `last_price_dollars`, `yes_bid_dollars`, `yes_ask_dollars` | snapshot taken at download time, so for a finished game it is the settled price near 0 or 1: **never use it as a forecast** |
| `candlesticks` | `end_period_ts`, `price_close`, `yes_bid_close`, `yes_ask_close` | hourly traded close and bid/ask close, in dollars (a price of 0.41 means 41%) |
| `candlesticks` | `volume`, `volume_fp` | the same quantity in an older and a newer column; one or the other is filled (see 2.5, M1) |
| `trades` | `created_time`, `yes_price_dollars`, `count_fp`, `taker_side` | each fill with its time and size |

### 2.5 Known issues

| # | Issue | Evidence | Effect |
|---|---|---|---|
| M1 | Candle volume sits in two columns filled in different periods: `volume` (9,586,670 of 14,903,320 candles) and `volume_fp` (5,316,650); in `KXMLBGAME` 417,685 and 49,505 of 467,190 | verified 2026-11-17 | use `coalesce(volume_fp, volume)` after checking the two never disagree; use `trades` for exact volume |
| M2 | In the final hours the quoted bid and ask are junk (bid 0.00, ask 1.00) | last candle of one market (verified) | midpoint is useless near and after the end; only trust candles before first pitch |
| M3 | The first-pitch time is not stored in Kalshi | `close_time` and `expected_expiration_time` are game-end times | take first pitch from the MLB schedule (`game_date`) or from Polymarket `game_start_time` |
| M4 | The schedule time is the scheduled start, not the real first pitch | `mlb_api.schedule_hydrated.game_date` (a delay moves the real start) | pregame price taken a little late in a delayed game; measure how often |

## 3. Polymarket tables

| Dataset | One row is | Key | Rows (verified) |
|---|---|---|---|
| `events` | an event (a game or a season question) | `id`, `slug` | 11,653 |
| `markets` | one question under an event | `id`, `condition_id` | 233,923 |
| `outcomes` | one outcome token of a market | `market_id`, `outcome_index`; `token_id` | 467,846 |
| `prices` | one hourly price of one token | `token_id`, `t` | 16,043,908 |

Counts (verified 2026-11-17): 5,102 moneyline markets with a game start from 2025 on (2024: 3, 2025: 2,363, 2026: 2,742). The slug is `mlb-<away>-<home>-<date>` and outcome 0 is the away team, outcome 1 the home team (checked in section 7: final prices agree with Kalshi results in 99.93% of 4,007 games). Prices are hourly, stamped a few seconds past the hour, and keep moving during the game.

Notes (verified): `markets.game_start_time` holds the game start (for example `mlb-nyy-tor-2025-07-01`: 15:07 EDT); `markets.sports_market_type = 'moneyline'` is the game-winner question; the events' `start_time` is not yet compared with the game time (open question for C8 Step 3).

## 4. Why "which price" is a real question

| Fact | Consequence |
|---|---|
| Kalshi game markets keep trading during the game and close after it (verified: candle at 22:00 shows 0.97 while the pregame price was about 0.36) | "last price before close" is the answer, not a forecast; a forecast needs a time **before first pitch** |
| Trades exist at second resolution, candles hourly | for Kalshi any time (for example 15 minutes before first pitch) can be built from `trades`; for Polymarket only the last hourly price at or before the chosen time |
| Bid and ask exist in candles | the midpoint of bid and ask is a smoother price than the last trade when trading is thin |

### 4.1 Options for "the market's forecast"

| Option | Definition | Pros | Cons |
|---|---|---|---|
| A. Last pre-game price | last trade (Kalshi) or last hourly price (Polymarket) at or before scheduled first pitch | the market's final belief before play; the usual benchmark in sports betting ("closing line") | the closing line is not perfect; the price moves toward the lineup news, so a model must have the same information by that time |
| B. Fixed lead | price at first pitch minus a set time (for example 3 hours) | same moment for every game; fair if our model runs at that time | misses late lineup information; loses accuracy against A |
| C. Bid/ask midpoint | (best bid + best ask) / 2 at the chosen time | steadier on thin markets | only hourly (candles); spread junk near the end (M2) |

### 4.2 Literature note

Sports-betting sources treat the **closing line** (final pre-game price) as the standard benchmark and the best single estimate of the true probability, with caveats that it is not perfect and that its value depends on how liquid the market is. The sources found by one web search were mostly blogs plus one Harvard thesis on 88,000 MLB moneyline games; none is a peer-reviewed proof for prediction markets. Treat this as the working practice, to be tested by us (calibration of A against B on our own data), not as established fact. Sources: [Closing Line Value](https://sports-models-kb.pages.dev/closing-line-value-clv), [Karl Whelan on CLV](https://www.karlwhelan.com/?p=2595), [Harvard thesis](https://dash.harvard.edu/server/api/core/bitstreams/24950429-b1b7-4372-a029-1b68de1872e3/content).

### 4.3 Recommendation

Use **A as the primary benchmark**, built from Kalshi `trades` (and Polymarket hourly as a second market), and **B at 3 hours as a secondary row**, reporting both with Brier and log loss. Keep C as a robustness check on Kalshi candles. Decision belongs to the owner and goes into the spec for EXP-503 before any scoring.

## 5. Planned derived table

`market_game_prices` (see `docs/DATA_INVENTORY.md`): one row per game and market with the price at first pitch minus 0, 60 and 180 minutes, the result, and a flag for `scalar`. Needs `game_index` (C4) first for the game link.

## 6. Open questions

| # | Question | How to answer |
|---|---|---|
| 1 | Does Polymarket trade during the game too? | compare hourly prices around `game_start_time` for a finished game |
| 2 | What are the 22 `scalar` markets? | join their events to the schedule by date and teams |
| 3 | How often does the real first pitch differ from the scheduled time? | compare schedule `game_date` with the first Statcast pitch time if one exists |
| 4 | Why does Kalshi start on 2025-04-16 and not earlier? | check the series list for older game series names |

## 7. Kalshi and Polymarket on the same games (run 2026-11-17)

Lab: `workbooks/EXPLORE-kalshi-vs-polymarket.py` (exploration; every game both markets cover; charts `workbooks/images/explore_kalshi_vs_polymarket_*.png`). Pregame price of the home team: Kalshi last trade at or before game start; Polymarket last hourly price at or before game start; game start from Polymarket's `game_start_time`.

### 7.1 Counts

| Step | Count |
|---|---|
| Polymarket moneyline markets (2025 on) | 5,102 |
| Linked to a Kalshi game by date and team codes | 4,017 (the other 1,085 are probably before Kalshi began on 2025-04-16; not yet broken down) |
| With a result and a price within 3 hours of start on both | 3,931 |
| Polymarket final outcome agrees with Kalshi result | 99.93% of 4,007 |

### 7.2 Findings

| # | Finding |
|---|---|
| 1 | The two markets price a game almost identically before first pitch: correlation 0.987, 96.3% within 2 cents, median absolute difference 0.5 cents, mean Kalshi minus Polymarket +0.5 cents |
| 2 | Last price before start: Kalshi median 0.1 minutes before, Polymarket 14.9 minutes (hourly data) |
| 3 | Brier score: Kalshi 0.2426, Polymarket 0.2425; log loss 0.6778 and 0.6776. A coin flip scores 0.2500 and 0.6931. **This is the number a game model must beat.** Same in 2025 (n=1,873) and 2026 (n=2,058) |
| 4 | Both are close to calibrated; the extreme bins are thin (only about six bins have 20 or more games) |
| 5 | Home teams won 53.3% of these games |

### 7.3 What it means

- Using either market as the benchmark gives nearly the same answer; Kalshi has the finer time resolution, Polymarket carries the game start time.
- The market's edge over a coin flip is small (Brier 0.007 better), so a model must be calibrated to a fine degree, and a few cents of disagreement is meaningful.
- Polymarket history is hourly, so its in-game reaction lag cannot be measured from the lake; see `docs/BASEBALLPY_REQUESTS.md` R2 and R3.

### 7.4 Caveats

| # | Caveat |
|---|---|
| 1 | Pregame prices are last trades or hourly points, not quotes; thin trading can leave a stale price |
| 2 | A few outliers (Kalshi price near 0.01 or 0.99 against about 0.5 on Polymarket) look like bad last trades; not yet inspected |
| 3 | 2025 and 2026 only; doubleheaders and unlinked games excluded; no fees or spreads considered |
| 4 | Exploration: not a registry result, no held-out evaluation of any model |
