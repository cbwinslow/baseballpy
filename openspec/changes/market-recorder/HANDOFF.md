# HANDOFF: market recorder and market follow-ups (read this first in a new session)

Written 2026-11-17 by a planning session started from the `mlbpy` project. A new session in this repo can pick up here
with no other context. Nothing is built yet; everything below was planned and partly measured. Nothing is committed
(the owner commits; AGENTS.md: never push).

## 1. Who and why
- The owner runs two repos under `C:\Users\blain\projects`: `baseballpy` (this one: acquisition, data lake, live MLB
  streaming via `baseballpy live`) and `mlbpy` (analysis, labs, docs, models). `mlbpy` is a Quarto research site.
- North star: calibrated MLB win probabilities scored against Kalshi and Polymarket prices, later real-time paper
  trading. Every step is gated by the owner. **Claude never places real-money orders, never handles or stores API
  keys** (the owner creates them), and this repo's recorder is read-only.
- Why a recorder: a historical study in `mlbpy` found Kalshi prices move a median 4.6 s BEFORE MLB's feed play-end stamp
  (relative, not true latency; 16,607 big plays, 2025-2026). Real delays (feed, markets, our polling) can only be
  measured by recording with arrival stamps on one clock. Spring training starts February 2027, Opening Day late March
  2027. Offseason now (2026-11-17), but other sports' markets are live, so plumbing can be tested for real now.
- The owner is learning and dislikes jargon: plain words, summary first, a recommendation with pros and cons, details last.

## 2. The requests (originals copied to `context/`)
`context/mlbpy-BASEBALLPY_REQUESTS.md` is the source list R1-R7. Full research behind them:
`context/mlbpy-LIVE_FEEDS.md` (feeds, websocket facts, lag study) and `context/mlbpy-MARKETS.md` (market data reference).
Both are snapshots of mlbpy docs; treat their numbers as dated 2026-11-17.

| R | Item | Where planned |
|---|---|---|
| R1 | market websocket recorder (Kalshi + Polymarket), raw journal, typed tables, replay, reconnect, heartbeat, gaps, read-only | change `market-recorder` |
| R4 | one clock for MLB events and market messages, start-up clock check | `market-recorder` |
| R2 | Polymarket finer history | `market-history-followups` |
| R3 | Polymarket trades (wallet addresses = personal data) | ADR 148 OPEN, owner decides |
| R5 | Kalshi candle `volume` vs `volume_fp` | `market-history-followups` |
| R6 | TODO column descriptions in kalshi.md / polymarket.md | `market-history-followups` |
| R7 | older Kalshi MLB game series? | `market-history-followups` |

## 3. What exists now
- `openspec/changes/market-recorder/` (proposal, design, tasks, spec delta `market-recording`, this file, `context/`):
  tasks 0.1-8.1 = backlog B-483..B-501 (section AJ).
- `openspec/changes/market-history-followups/` (proposal, design, tasks, deltas for `polymarket-ingestion` and
  `kalshi-ingestion`): backlog B-502..B-512 (section AK).
- ADR 145 shape/journal, 146 `websockets` library, 147 arrival clock (all Proposed, owner confirms), 148 Polymarket
  trades (OPEN), 149 fine prices as separate dataset (Proposed). In `docs/DECISIONS.md`.
- `docs/sources/polymarket.md`: R2 answer written. `docs/agents/PROJECT_MAP.md` regenerated. `EXECUTION_ORDER.md` has an entry.
- Gates run: `tests/test_agent_runbooks.py`, `tests/test_spec_scenarios.py` pass; `openspec validate` passes for both
  changes; `docs generate --check` clean. Full test suite was NOT run.

## 4. Measured evidence (2026-11-17, read-only, public APIs, by hand; scripts still to write)
- **R2:** `GET clob.polymarket.com/prices-history?market=<token>&startTs&endTs&fidelity=N` for closed markets: fidelity
  60/30/10/5/2/1 and 0 all HTTP 200 (0 = same as 1). 1-day window gave 22/44/135/278/1,392 points for 60/30/10/5/1. A
  2025-04-30 game token gave 1,440 per-minute points. 14-day window at fidelity 1 OK; 16-day HTTP 400. Only one old and one
  new token tried; thin markets have gaps (1,392 of 1,440).
- **R5:** lake `processed/kalshi/candlesticks`: 14,903,320 candles; `volume` set on 9,586,670, `volume_fp` on 5,316,650; zero
  with both, zero with neither, zero disagreements (both `decimal(18,2)`). Open interest pair not yet checked.
- **R7 (preliminary):** `GET api.elections.kalshi.com/trade-api/v2/series?category=Sports` (public, 4,300 series): every
  non-esports series with `MLB` in the ticker (186) is already in the lake (189 in lake). No non-`KX` MLB game series. Only
  `MLBCBA` (one market, 2021-11-02, CBA) predates 2025. Not checked: other categories, historical-markets route for
  `KXMLBGAME` before 2025-04-16, event title search. Series worth knowing for February: `KXMLBSTGAME` (spring training),
  `KXMLBF5`, `KXMLBRFI`, `KXMLBSPREAD`, `KXMLBTOTAL`.
- **Provider facts (from vendor docs via mlbpy research, mostly UNVERIFIED in code):** Kalshi ws
  `wss://api.elections.kalshi.com/trade-api/ws/v2`, signed handshake headers (existing `sources/kalshi/signing.py`,
  `KalshiConfig` reads `BASEBALLPY_KALSHI_KEY_ID` / `BASEBALLPY_KALSHI_PRIVATE_KEY_PATH`), channels `ticker`, `trade`,
  order book (maybe private), server pings after 10 s silence. Polymarket market channel
  `wss://ws-subscriptions-clob.polymarket.com/ws/market` (no key; send text `PING` every 10 s), sports channel
  `wss://sports-api.polymarket.com/ws` (scores, informational, may be delayed). Message timestamps, sequence fields,
  subscription limits: unknown, tasks 2.1/2.2 must probe.
- Lake facts: Polymarket `prices` hourly, key `(token_id, t)`; Kalshi markets/trades/candles are in the lake; Polymarket
  history is hourly by OUR choice (ADR 77).

## 5. Key design choices already made (see ADRs and `design.md` for reasons)
Separate `baseballpy record markets` command (not inside `live`); one journal per connection on the `core/responselog.py`
container with group commit (100 ms or 256 msgs); `websockets` lib only in `core/ws.py`; `ArrivalClock` (monotonic,
microsecond UTC) + SNTP check via stdlib, offset logged never applied; MLB live journal moves to the same clock;
typed datasets from journal via pure normalizers; read-only allowlist; no key in any file; finer Polymarket prices as
separate opt-in dataset `prices_fine`; coalesced Kalshi volume as a VIEW column (`volume_coalesced`), stored columns
untouched. Linking markets to games and all analysis stay in `mlbpy`.

## 6. How to start (follow AGENTS.md section 14)
1. Read `AGENTS.md`, this file, then the two `design.md` files, `docs/agents/BACKLOG.md` sections AJ and AK,
   `docs/agents/AGENT_BOARD.md`. Run `git status`.
2. Claim a task: `uv run baseballpy agent claim B-xxx --agent <name> --files <paths>`; release with
   `uv run baseballpy agent release B-xxx "<summary>"`.
3. Tests first, one slice per commit; tick `tasks.md`; update `BACKLOG.md` status (finished rows lose their backticks so
   `tests/test_agent_runbooks.py` ignores them); `uv run python scripts/project_map.py`; gates: `pytest`, `ruff check`,
   `ruff format --check`, `mypy --strict src`, `docs generate --check`, `openspec validate --specs`. Never push.
4. Docs under `docs/` use CRLF line endings; `openspec/` files use LF; keep each file's style.
5. Banned (AGENTS.md 14.3): httpx outside `core/http.py`, `requests`/`aiohttp`, manual sleep/retry loops, `os.environ`
   outside `core/config.py`, hand-edited generated files, new runtime deps without change + ADR + `TOOLING.md` row +
   `docs/references/` excerpt. No Claude subagents unless the owner asks.

## 7. Suggested order for the next session (READY items, no owner input needed)
1. B-503 then B-504: R2 probe script and `prices_fine` (cheap, high value). 2. B-507, B-508: R5. 3. B-511: R7 sweep.
4. B-485, B-486, B-487: arrival clock and MLB journal on it. 5. B-488: Polymarket websocket probe. 6. B-490, B-491
(after the owner accepts ADR 146), B-492, B-493, B-495, B-496: journal, `core/ws.py`, Polymarket recorder, typed tables.
7. B-509, B-510: R6 descriptions. Then B-497-B-499 (time join, CLI, one-hour plumbing run).
Blocked on the owner: B-483 (confirm ADRs 145-147; B-491 depends on it), B-484 (create read-only Kalshi key, then B-489 and
B-494), B-505 (approve download size), B-506 (R3 decision, recommend not now), B-500 (February-March 2027 recording).

## 8. Open questions the work must answer (do not guess)
Do Kalshi/Polymarket messages carry provider timestamps and sequence numbers? Does a read-only Kalshi key get order-book
data? Subscription limits per socket? Does every Polymarket game token have minute data back to 2025? Does open interest
follow the same two-column pattern as volume? Disk per game night?

## 9. Back in mlbpy (do not edit from here)
The owner ticks R1-R7 in `mlbpy/docs/BASEBALLPY_REQUESTS.md` ("in baseballpy backlog"; R2 answer measured). When the
recorder produces data, mlbpy builds `game_index`/`market_game_prices`, the lag study and models on top of it.
