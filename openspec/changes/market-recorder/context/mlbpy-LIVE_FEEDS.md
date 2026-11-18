# Live feeds: game state and market prices in real time

Research note for stage L3 of the live betting path (`docs/ANALYSIS_PLAN.md`, section 13). Written 2026-11-17, in the offseason, so **no real game was observed**: nothing here is a measured live delay. Labels: **verified** (run by us today), **doc** (read in an official or library doc), **web** (found by search, unofficial, check before relying), **hypothesis** (our guess).

## 1. Bottom line

| Question | Answer |
|---|---|
| Can `baseballpy` fetch live game data? | Yes: `baseballpy live` and `baseballpy stream` exist (doc, code read) |
| Can `baseballpy` record live market prices? | No. It downloads Kalshi and Polymarket in batches (REST); there is no websocket recorder (code search, 2026-11-17) |
| Do both markets offer real-time feeds? | Yes: both have websockets (doc) |
| Do we know how big the delays are? | No. Nobody documents the MLB feed's delay (web); we must measure it, starting in spring training |
| Is there anything to do before March? | Yes: build the market recorder, write the measurement plan, estimate reaction lag from history (section 6) |

## 2. The delay chain (what we need to measure)

A bet is only useful if the model's information is fresher than the price it is compared with. Each link adds delay.

| # | Link | Known now | How to measure |
|---|---|---|---|
| 1 | Real event on the field to MLB's feed publishing it | unknown (hypothesis: seconds to tens of seconds) | compare feed event time with arrival time, and with market reaction |
| 2 | Feed publishing to our poll | poll every 5 s by default, plus a check for change first (doc, `baseballpy` config) | log `received_utc` (the streamer already stamps microseconds) |
| 3 | Network to each host | verified below, 41 to 388 ms | repeated timing during games |
| 4 | Market reaction to the event | unknown; fast bettors may already watch TV or faster feeds (hypothesis) | align market trade times to feed event times |
| 5 | Our model computing a probability | to be built | time the model |
| 6 | Our order reaching the exchange | needs credentials; paper trading first | log send and acknowledge times in paper mode |

Takeaway: links 1 and 4 decide whether an in-game edge can exist at all; links 2, 3, 5, 6 are engineering we control.

## 3. MLB game feed

| Item | Fact | Label |
|---|---|---|
| Endpoint | `https://statsapi.mlb.com/api/v1.1/game/{game_pk}/feed/live`, with `/timestamps` and `/diffPatch` | doc (baseballpy `stream.py`), web |
| Method in `baseballpy` | ask `timestamps` whether the game changed, fetch only the patch between the last and newest timecode, apply it; full feed as fallback | doc (code read) |
| Poll interval | 5.0 s default (`BASEBALLPY_STREAM_POLL_INTERVAL_SECONDS`); schedule checked every 60 s; starts following a game 30 min before first pitch; up to 20 games at once | doc (config read) |
| Receive stamp | every event carries `received_utc` in microseconds | doc (code read) |
| Journal | `baseballpy live` keeps every poll answer in `raw/mlb_api/_live` and exposes rows as dataset `game_live_events` | doc (CLI doc) |
| Official update rate or latency | not published anywhere we found | web search, no result |
| Timecode format | `YYYYMMDD_HHMMSS` | doc (code) |
| Rain delay | produces no events; idle limit set to 6 hours | doc (code) |
| Terms of use | not checked; check before heavy polling | open |

## 4. Market feeds

| Item | Kalshi | Polymarket |
|---|---|---|
| Real-time channel | websocket `wss://api.elections.kalshi.com/trade-api/ws/v2` (doc) | market channel `wss://ws-subscriptions-clob.polymarket.com/ws/market` (doc) |
| Auth to listen | signed handshake headers (key id, signature, timestamp) on every channel; `ticker` and `trade` are the public channels; order book updates are listed as private (doc; a third-party SDK says otherwise, so check) | none stated (doc) |
| Messages | `ticker` (best bid, best ask, last price, volume), `trade`, order book snapshot plus deltas (doc, partly web) | `price_change`, `last_trade_price`, book events (doc) |
| Keepalive | server pings after 10 s of silence (doc) | send `PING` every 10 s (doc) |
| Message timestamps | not shown on the page read; check the websocket reference | not checked |
| Live scores | none | separate sports websocket `wss://sports-api.polymarket.com/ws`, streams score, period, live and ended for every game; the doc warns it may be delayed and is informational (doc) |
| REST round trip from this machine | median 57 ms (verified, 8 requests) | median 77 ms (gamma), 192 ms (CLOB time) (verified) |
| In-game trading | yes (verified in our data; prices move about 5 s before the feed stamp, section 7 of LIVE_FEEDS.md) | not checked |
| Orders | need an account and signed keys; never in this repo | same |

MLB schedule host round trip from this machine: median 66 ms (verified). One run of 8 requests per host in the offseason; treat as a floor, not a game-night figure.

## 5. What `baseballpy` has and lacks

| Capability | Status |
|---|---|
| Follow live games, journal every poll, store events | exists (`baseballpy live`, `baseballpy stream`) |
| Replay a stored game | exists (journal replay module) |
| Batch download of Kalshi and Polymarket markets, trades, candles | exists |
| Live market websocket recorder with arrival stamps | **missing** |
| One clock and one store for game events and prices together | **missing** (needed to align them) |
| Roadmap item "live win probability and run expectancy ingestion" | listed, not built (ROADMAP.md item 13) |

Recommendation: add the market recorder to `baseballpy` (owner of acquisition), reusing its journal pattern, so game events and prices land in one lake with the same clock.

## 6. How we find the delays

| Step | When | What | Result |
|---|---|---|---|
| 1 | now | Estimate historical market reaction time: for finished 2025 and 2026 games, line up Kalshi trade times (seconds) with play end times from the stored game data, around large price moves such as home runs | rough reaction lag, no new data needed; needs the stored games to carry event timestamps (not yet verified) |
| 2 | now | Write the recorder spec: what to store per message, clock sync (system clock checked against network time), disk and rate limits | spec in `specs/` |
| 3 | now | Build and test the recorder against the demo environment and on replayed data | tested code |
| 4 | Feb to Mar 2027 (spring training games) | record real games: feed events, Kalshi, Polymarket, all stamped on arrival; check which spring games have markets at all | first real delays, and whether markets exist for spring games (unknown) |
| 5 | Opening Day onward | a month of recording, then measure links 1 to 4 per game | delay table with uncertainty |

## 7. Result of step 1: historical reaction lag (run 2026-11-17)

Lab: `workbooks/EXPLORE-market-reaction-lag.py` (exploration; full population of linkable games, no subsample). Charts: `workbooks/images/explore_reaction_lag_hist.png`, `explore_reaction_move_vs_wpa.png`, `explore_reaction_lag_by_swing.png`.

### 7.1 Setup and counts

| Step | Count |
|---|---|
| Kalshi game events (2025-2026) | 4,671 (parsed pattern; 46 doubleheader events `...G1`/`...G2` left out) |
| Linked to an MLB game by date and team codes | 4,511 |
| No scheduled game that date | 95 |
| Ambiguous (same date and teams) | 19 |
| Plays with a win-probability swing of 10 points or more, in linked games | 20,143 (4,343 games) |
| Trades inside the 300 s windows | 11,333,535 |
| Plays with a trade before and after | 19,330 |
| Plays with a clear move (5 cents or more, same direction as the feed, 3 or more trades after) | 16,607 |

### 7.2 Findings

| # | Finding | Label |
|---|---|---|
| 1 | The home team's Kalshi price crossed halfway to its new level a **median of 4.6 s before** the feed's play-end stamp (IQR -15.1 s to +6.1 s); 62.3% of plays moved before the stamp | verified, with caveats below |
| 2 | Bigger swings move earlier: median -3.8 s for 10-20 points, -6.6 s for 20-30, -9.1 s for 30+ | verified |
| 3 | A second cluster of plays sits near -25 s (histogram); cause unknown | open |
| 4 | Price changes follow the feed's win-probability direction, but the price moves more than the feed's win probability (slope above 1 in the scatter); the 90 to 240 s "after" window can include later plays | observation, untested |
| 5 | 10 of the 11 events with `scalar` results have no scheduled game that date (the games were probably not played as scheduled) | verified count, cause hypothesis |

### 7.3 What it means

- The market is not waiting for MLB's feed. By the time the feed stamps a play as ended, the price has typically already moved. A strategy that **reacts to the feed** after a play is probably late.
- Our own polling (5 s default) and the feed's publish delay come **on top of** this, so the true gap is larger than 4.6 s. This is the first evidence that in-game edges from the public feed alone are unlikely; edges would have to come from a model that already knows what the price should be before the play (pregame and state-based fair value), not from speed.
- Real delay measurements still need the recorder (stage L3).

### 7.4 Caveats

| # | Caveat |
|---|---|
| 1 | The stamp `about_end_time` is MLB's own record; we do not know how it relates to the real instant of the play, so lag is relative, not true latency |
| 2 | "Halfway to the new price" is a crude move detector; sparse trades make it noisy; a better estimate would use order book quotes |
| 3 | Only plays with a swing of 10 points or more were used; small plays may behave differently |
| 4 | 2025-2026 only (Kalshi game contracts start 2025-04-16); doubleheaders excluded |
| 5 | The lab is exploration: not in the registry, not yet tested as a library function |

## 8. Decisions needed from the owner

| # | Decision | Options | Recommendation |
|---|---|---|---|
| 1 | Where the recorder lives | `baseballpy` (shared acquisition) or `mlbpy_lab` | `baseballpy`, since it already owns the live game stream |
| 2 | Kalshi API key for listening | create a read-only market-data key, or listen on public REST only | create a key yourself; I never handle it; REST polling is a fallback |
| 3 | Do step 1 (historical reaction lag) now | yes or wait | yes: no cost and it tells us whether in-game edges are even plausible |

## 9. Sources

- [Kalshi websocket quick start](https://docs.kalshi.com/getting_started/quick_start_websockets)
- [Polymarket websocket overview](https://docs.polymarket.com/market-data/websocket/overview.md)
- [Polymarket market channel](https://docs.polymarket.com/market-data/websocket/market-channel.md)
- Unofficial MLB feed notes: [pymlb-statsapi game schema](https://pymlb-statsapi.readthedocs.io/en/latest/_sources/schemas/game.rst.txt), [mlb-api Rust crate](https://docs.rs/crate/mlb-api/0.1.4/source/src/requests/game/live_feed.rs)
- `baseballpy`: `src/baseballpy/sources/mlb_api/stream.py`, `docs/CLI.md`, `core/config.py`
