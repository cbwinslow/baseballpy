# Proposal: market-recorder

Requests R1 (market recorder) and R4 (one clock for games and markets) of the `mlbpy` project
(`mlbpy/docs/BASEBALLPY_REQUESTS.md`, written 2026-11-17).

## Why
- The owner's goal is calibrated MLB win probabilities scored against Kalshi and Polymarket prices, and later
  paper trading in real time. The real delays (the MLB feed, the markets, our own polling) cannot be measured from
  history. A historical study (`mlbpy` EXPLORE lab, 16,607 big plays) found Kalshi prices moving a median of about
  4.6 s *before* the MLB feed's play-end stamp, but that is a relative number: only a recorder that stamps every
  message on arrival, on one clock, can measure true delays.
- `baseballpy` follows live MLB games (`baseballpy live`, change `live-mlb-capture`) but has no market websocket
  recorder. The lake holds only batch downloads (Kalshi trades and candles; Polymarket hourly prices).
- Spring training starts in February 2027 and Opening Day is in late March 2027: the recorder must be finished and
  proven before February. The offseason is a feature: other sports' markets are live now, so the plumbing can be
  tested for real before the first MLB game.

## What changes (five slices, each useful alone)
1. **One arrival clock (R4).** `core/clock.py`: microsecond UTC arrival stamps from one monotonic source, a start-up
   check against network time (SNTP) logged as an audit record, used by the market recorder and by the live MLB
   journal, so the two can be joined by time.
2. **Raw market journal.** Every websocket message of Kalshi and Polymarket appended, before it is parsed, to a
   per-connection journal with its arrival stamp, connection id and connection sequence number.
3. **Recorder.** `baseballpy record markets`: Kalshi (`ticker`, `trade`, order-book channels where the key allows)
   and Polymarket (market channel and the sports score channel). Reconnect with jittered backoff, heartbeat and
   silence watchdog, gap detection with a resync marker. Read-only by construction; no key in the repo.
4. **Typed lake tables.** Normalizers turn journal records into typed Parquet datasets in the lake (own schemas,
   `_extras`, quarantine), written as committed segments while the recorder runs; readable by DuckDB at once.
5. **Replay and time join.** `record replay` rebuilds the same rows from a journal; a test joins a replayed MLB
   game journal and a replayed market journal by time.

## Not in this change
- Order placement of any kind, now or later (Claude never places orders; any bot is the owner's own code, gated
  in `mlbpy`). The recorder has no code path that sends an order.
- Linking a market to an MLB game (`game_index`, `market_game_prices`), reaction-lag and edge analysis, models:
  these stay in `mlbpy`.
- Polymarket trades with wallet addresses (R3): decided separately in `market-history-followups`.
- A message broker (see `live-mlb-capture` design section 4; the same reasoning holds).

## Impact
- New spec `market-recording` (delta below). Deltas for `real-time-streaming` (the shared clock in the MLB journal)
  and `cli-and-ingest` (`record`) are written with tasks 1.3 and 7.1.
- New runtime dependency `websockets` (ADR 146; `TOOLING.md` row and reference excerpt required before any code).
- ADRs: 145 (shape), 146 (library), 147 (clock). Docs: websocket sections in `docs/sources/kalshi.md` and
  `docs/sources/polymarket.md`, `docs/CLI.md` (generated), `docs/QUICKSTART.md`.
- Rollback: additive; remove the `record` command, the datasets and the dependency and nothing else changes.

## Owner needs
- Confirm ADRs 145 to 147 (task 0.1).
- Create a **read-only Kalshi API key** yourself, keep the private key file outside the repo and point
  `BASEBALLPY_KALSHI_KEY_ID` and `BASEBALLPY_KALSHI_PRIVATE_KEY_PATH` at it (task 0.2). Claude never handles it.
  Polymarket needs no key.
- Approve the long live runs (one-hour plumbing run, spring-training recording).

Note on the spec delta: scenarios say "Will be verified by" because the tests do not exist yet; task 8.1 turns each into "Verified by" when the delta is merged into `openspec/specs/market-recording/spec.md`.

Handoff for a new session: `HANDOFF.md` in this folder (context, evidence, order, owner needs); source documents from
the `mlbpy` project are copied to `context/`.
