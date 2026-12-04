# Tasks: market-recorder

Order: 0 (owner) first and in parallel with 1; then 1, 2.1, 3, 4.1, 4.2 (Polymarket needs no key, so the first real
hour can run early), then 2.2 and 4.3 (Kalshi, after the key), 5, 6, 7, 8. Tests are written first in every slice.
Target: slices 1 to 7.2 done before February 2027 (spring training).

- [x] 0.1 Owner confirms ADR 145 (shape and journal), 146 (`websockets`) and 147 (arrival clock, SNTP check).
  Done when the three ADRs say "Accepted" with the date, or the owner's changes are written into them.
- [x] 0.2 Owner creates a read-only Kalshi API key, keeps the private key file outside the repo and sets
  `BASEBALLPY_KALSHI_KEY_ID` and `BASEBALLPY_KALSHI_PRIVATE_KEY_PATH`. Claude never sees the key.
  Done when `baseballpy doctor` reports the Kalshi key as usable (no value printed).
- [x] 1.1 Tests first: `tests/test_arrival_clock.py` (monotonic and non-decreasing with a fake source that jumps back;
  microsecond resolution; the SNTP offset maths on canned packets; the verdicts warn and refuse; the audit record
  `clock_check` has offset, round trip, server and verdict; a hypothesis test on packet parsing).
  Done when the tests fail for the missing module.
- [x] 1.2 `core/clock.py` (`ArrivalClock`, `ClockSource` Protocol, SNTP check with stdlib `socket`), settings in
  `core/config.py` (servers, thresholds, `BASEBALLPY_CLOCK_*`), audit record. Done when 1.1 passes and
  `tests/test_architecture.py` still passes.
- [x] 1.3 Put the MLB live journal on the same clock: check the resolution and source of its `fetched-at` stamp; if it
  is not microsecond arrival time from `ArrivalClock`, switch it with a record-format version bump (old journals still
  read); the stamp is taken when the answer arrives. Spec delta for `real-time-streaming`.
  Done when `tests/test_live_journal.py` and `tests/test_mlb_stream.py` pass and a new test shows the stamp comes from
  the shared clock.
- [x] 2.1 Probe and research Polymarket: capture a few minutes of the market channel and the sports channel (public, no
  key), save sanitized fixtures under `tests/fixtures/market_ws/`; read the vendor reference and open-source clients;
  write the message shapes, timestamp fields, hash or sequence fields, subscription limits and the REST book
  snapshot route into `docs/sources/polymarket.md` and the evidence log of `design.md`; add `docs/polymarket_ws_probe.json`.
  Done when every UNVERIFIED line of design section 1 for Polymarket is verified or marked unsupported with evidence.
- [x] 2.2 Probe and research Kalshi (needs 0.2): the same for the `ticker`, `trade` and order-book channels with the
  owner's key (the probe runs on the owner's machine; no key value is printed or saved); the command allowlist
  for the read-only test; sequence fields; whether a read-only key gets order-book data.
  Done when every UNVERIFIED line of design section 1 for Kalshi is verified or marked unsupported with evidence.
- [x] 3.1 Tests first: `tests/test_market_journal.py` (group commit flushes at 100 ms or 256 messages; the arrival stamp
  is taken before queueing; a torn last record is cut with a warning and the next record follows whole; a restart
  never reuses a connection id; replay returns the same bytes and stamps; the journal folder is hidden from the layout
  audit and the raw converter; hypothesis on arbitrary payload bytes).
  Done when the tests fail for the missing journal.
- [x] 3.2 `core/ws.py` (the only importer of `websockets`; connect, heartbeat helpers, reconnect policy with tenacity),
  the market journal writer and reader on the `core/responselog.py` container, the dependency with its `TOOLING.md`
  row and `docs/references/websockets.txt`, the architecture test rule for `websockets`. Done when 3.1 passes,
  `uv lock` is updated and `tests/test_architecture.py` passes.
- [x] 4.1 Tests first: `tests/test_market_recorder.py` against an in-process fake server (reconnect after a drop gets a
  new connection id and a gap marker; silence triggers the watchdog; a sequence gap triggers resubscribe and a marker;
  a bad message goes to quarantine and stays in the journal; a full queue slows the reader and drops nothing; `Ctrl-C`
  flushes; only allowlisted messages are ever sent; no key, key id or signature appears in any file written; no
  module imports an order route). Done when the tests fail for the missing recorder.
- [x] 4.2 Polymarket recorder: market channel and sports channel, subscription planner from the lake catalog plus a REST
  refresh, `PING` loop, REST book snapshot after a reconnect. Done when the Polymarket part of 4.1 passes.
- [x] 4.3 Kalshi recorder: signed handshake from `signing.py`, `ticker`, `trade` and order-book channels as the key
  allows, sequence-gap resync. Done when the Kalshi part of 4.1 passes (after 2.2).
- [x] 5.1 Tests first: `tests/test_market_normalize.py` (schemas from the probes, `_extras` keeps unknown fields,
  quarantine on bad cells, key `(connection_id, conn_seq)` unique, a rebuild from the journal gives identical rows,
  a DuckDB query sees rows while the recorder runs, no double count after a crash and restart).
  Done when the tests fail for the right reason.
- [x] 5.2 Normalizers and registered datasets (design section 6), segment writer, views, generated docs, `record convert`.
  Done when 5.1 passes, `docs generate --check` and `openspec validate --specs` pass.
- [ ] 5.3 `verify-roundtrip` coverage for the journal tables: a count check per `ws_*` dataset that counts the matching
  frames in the journal with a plain JSON parse (independent of the normalizer) and compares with the stored rows.
  Done when `baseballpy verify-roundtrip kalshi polymarket` no longer lists the `ws_*` tables as skipped.
- [x] 5.4 Close the gaps found against the official specs (ADR 150): a contract test that compares the field lists of the
  Kalshi and Polymarket AsyncAPI files (small JSON extracts with source URLs, in `tests/fixtures/market_ws/`) with the columns of the
  `ws_*` tables; Polymarket subscribe frames set `custom_feature_enabled` (allow-list and tests updated); new tables
  `ws_best_bid_ask`, `ws_tick_size_changes`, `ws_new_markets`, `ws_market_resolved`; the Kalshi `market_lifecycle_v2` channel and
  table `ws_market_lifecycle`; docs regenerated. Done when the contract test passes and a short live run shows rows in each new table.
- [x] 5.5 Never stop reading while the books are re-fetched (soak 2: 11 to 13 s stall after every reconnect, then the
  server closed with 1013 `slow consumer`, in loops of up to 9). The REST snapshot runs beside the read loop and is
  cancelled with the connection. Done when a test with a snapshot that never returns still journals the live messages,
  and a live reconnect shows the first live message within 2 s of the subscribe.
- [x] 5.6 A failed reconnect snapshot never stops the recorder (soak 2: the second Polymarket recorder died with
  `HostBusyError` after 3 hours). The failure is logged and written to the audit log. Done when a test with a snapshot
  that raises keeps recording and finds the audit record.
- [ ] 5.7 Every message of the Kalshi lifecycle channel counts toward its sequence and reaches a table (soak 3:
  `milestone_updated` was not counted, so each one looked like a gap and reconnected the socket). New tables
  `ws_event_lifecycle`, `ws_milestones`, `ws_event_fees`. Done when the contract test covers all lifecycle messages,
  the real journals show no sequence gap when re-read, and their conversion fills the new tables.
- [x] 6.1 Tests first and then the doc: `tests/test_market_time_join.py` replays a game journal and a market journal and
  joins them by arrival time with a DuckDB `ASOF JOIN`; the clock check is logged; the SQL is in `docs/QUICKSTART.md`.
  Done when the test passes (R4 Done-when).
- [x] 7.1 `baseballpy record markets` and `baseballpy record replay` (options: source, date, markets, out dir,
  `--require-clock-check`), audit records, `doctor` lines, `docs/CLI.md` regenerated. Done when the CLI tests with
  `CliRunner` pass and the docs check passes.
- [x] 7.2 One-hour plumbing run on real markets in the offseason (Polymarket, plus Kalshi with the key): messages per
  second, bytes per hour, reconnects, gaps, loss window, memory. Numbers into design section 7 and the evidence log.
  Done when the run produced typed tables and a replay of its journal reproduced the same rows (R1 Done-when).
- [ ] 7.3 In-season check, spring training and Opening Day 2027 (owner machine): clock check, arrival-versus-provider
  delay of both markets, the Kalshi-versus-MLB-feed lag measured on the shared clock. Numbers into design.
  Done when the measured delays are written here and in mlbpy `docs/data/LIVE_FEEDS.md`.
- [ ] 8.1 Spec `market-recording` and deltas merged with `Verified by` lines, ADRs 145 to 147 accepted, source docs and
  CLI docs final, gates green, `EXECUTION_ORDER.md` updated, change archived.
  Done when `openspec validate --specs` passes and the change is under `openspec/changes/archive/`.
