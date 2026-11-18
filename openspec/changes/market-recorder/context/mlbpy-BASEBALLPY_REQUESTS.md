# Requests for the baseballpy backlog

Status 2026-11-17: R1-R7 planned in baseballpy as OpenSpec changes `market-recorder` and `market-history-followups` (ADRs 145-149, backlog B-483 to B-512); nothing committed there yet and no code written.

Why this file exists: acquisition belongs to `baseballpy` (root `AGENTS.md`, "Ownership"); analysis stays in `mlbpy`. These are the tasks `mlbpy` needs from it so they are not forgotten. `baseballpy` works from OpenSpec changes and `docs/agents/BACKLOG.md`, so each request below becomes a change there. Status is tracked here until it is in their backlog. Written 2026-11-17.

## 1. Why these are needed

| Need | From |
|---|---|
| Real delays (feed, markets) cannot be measured from history; only a recorder can | `docs/data/LIVE_FEEDS.md` section 7 |
| Polymarket history is hourly, so no lag study on it | `docs/data/MARKETS.md` section 7 |
| Opening Day 2027 (late March) is the first real chance; spring training games start in February | season calendar |

## 2. Requests

| ID | Request | Done when | Priority | Status |
|---|---|---|---|---|
| R1 | **Market recorder.** Websocket listeners for Kalshi (`ticker`, `trade`, order book updates where the key allows) and Polymarket (market channel, plus the sports score channel). Every message stored raw with arrival time in microseconds (UTC) and a connection id, in a journal like the live MLB one, plus typed Parquet tables in the lake. Reconnect, heartbeat, sequence-gap detection. Read-only: no orders, no keys stored in the repo | a replayed journal reproduces the same rows; a one-hour run against real markets produces typed tables; docs in `docs/sources/` | high (before February 2027) | planned in baseballpy (OpenSpec, uncommitted there) |
| R2 | **Finer Polymarket history.** Test whether `prices-history` accepts a `fidelity` below 60 minutes for closed markets (the docs say hourly is what we use). If it does, add a finer dataset or option | a measured answer in the source doc; if possible, minute-level prices for 2025-2026 games | high (cheap to test) | planned in baseballpy (OpenSpec, uncommitted there) |
| R3 | **Polymarket trades** (v2 trades route; wallet addresses and profile names are personal data): decide whether to ingest, and if so how to handle personal fields | an owner decision recorded as an ADR; if yes, a dataset without personal fields or with them hashed | medium | planned as an open ADR question; needs owner decision |
| R4 | **One clock for games and markets.** Live MLB events and market messages carry comparable arrival stamps (same clock, checked against network time at start), so they can be joined by time | a test that joins a replayed game journal and market journal by time; the clock check is logged | high | planned in baseballpy (OpenSpec, uncommitted there) |
| R5 | **Kalshi candle volume.** `volume` (older) and `volume_fp` (newer) are filled in different periods (verified 2026-11-17); document and expose one `volume` that coalesces them, after checking they never disagree where both exist | the check result in `docs/sources/kalshi.md`; one documented column | low | planned in baseballpy (OpenSpec, uncommitted there) |
| R6 | **Fill the TODO descriptions** in `docs/sources/kalshi.md` and `polymarket.md` (many column cells say TODO) | no TODO cells left in those two files | low | planned in baseballpy (OpenSpec, uncommitted there) |
| R7 | **Older Kalshi MLB game series.** Contracts under `KXMLBGAME` start on 2025-04-16. Check whether older or differently named game series exist and are in scope | the answer in `docs/sources/kalshi.md` | low | planned in baseballpy (OpenSpec, uncommitted there) |

## 3. What stays in mlbpy

| Item | Where |
|---|---|
| Kalshi-to-MLB and Polymarket-to-Kalshi game linking | `game_index` and `market_game_prices` derived tables (C4, EXP-503) |
| Reaction-lag and benchmark analysis | `workbooks/EXPLORE-*.py`, then registry experiments |
| Models, edge rule, paper trading | `sabermetricspy` and `mlbpy` (live betting path, `docs/ANALYSIS_PLAN.md` section 13) |

## 4. Owner decisions pending

| # | Decision | Recommendation |
|---|---|---|
| 1 | R3: ingest Polymarket trades with wallet data? | not now; hourly prices are enough until a model beats the closing price |
| 2 | Kalshi key for listening (read-only), created by the owner | create it before February 2027; Claude never handles it |
