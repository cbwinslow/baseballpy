# Design: market-recorder

Status: PLAN (2026-11-17). Nothing here is built. Facts marked UNVERIFIED must be probed (tasks 2.1 and 2.2) before
a schema or a rule depends on them; never invent a field name (AGENTS.md section 11.2).

## 1. What the providers say (research, 2026-11-17, from `mlbpy/docs/data/LIVE_FEEDS.md` section 4 and the vendor pages)

| Item | Kalshi | Polymarket |
|---|---|---|
| Market channel | `wss://api.elections.kalshi.com/trade-api/ws/v2` | `wss://ws-subscriptions-clob.polymarket.com/ws/market` |
| Listening needs a key | handshake headers signed with the owner's key (key id, timestamp, signature), same scheme as REST (`sources/kalshi/signing.py` exists) | none stated |
| Channels / events | `ticker` (best bid and ask, last price, volume), `trade`, order-book snapshot plus deltas (listed as private by the doc; a third-party SDK says otherwise: UNVERIFIED) | `price_change`, `last_trade_price`, book events |
| Keepalive | server pings after about 10 s of silence; the client must answer (the library does) | the client sends the text `PING` about every 10 s and expects `PONG` |
| Scores | none | separate socket `wss://sports-api.polymarket.com/ws`: score, period, live, ended for every game (informational, may be delayed) |
| Message timestamps | UNVERIFIED (check the reference) | UNVERIFIED |
| Sequence numbers | per-subscription `sid` and `seq` on order-book channels: UNVERIFIED | none known; book events carry a hash: UNVERIFIED |
| Subscription limits | UNVERIFIED | UNVERIFIED (number of asset ids per socket) |

Search before building (AGENTS.md 13.2) is task 2.1/2.2: read the vendor reference pages, the open-source clients
(`py-clob-client`, Kalshi's starter code, community recorders) and record what they do for reconnects, resync and
limits in this file ("Evidence log", below).

## 2. Shape (one process, one event loop, no new service)

    subscription planner (today's MLB game markets: lake catalog + REST refresh every few minutes)
            | market tickers (Kalshi), token ids (Polymarket)
            v
    one task per socket: kalshi-ws, polymarket-market-ws, polymarket-sports-ws
       | each message: arrival stamp (core/clock) -> journal append -> bounded queue
       |        reconnect (tenacity, jitter) / silence watchdog / gap marker
       v
    market journal  raw/<source>/_market_ws/<UTC date>/<connection_id>.journal.zst     [slice 2]
            | records
            v
    normalizers (pure; schemas from probes) -> segment writer (commit every N s) -> typed datasets   [slice 4]

Layers keep the AGENTS.md section 2 boundaries: `core/ws.py` is the only module that imports `websockets` (same rule as
`httpx` in `core/http.py`); extractors do not import DuckDB; normalizers are pure functions; sinks do not import
network libraries. The recorder registers as an `IngestAdapter`-compatible source only for its datasets (the batch
runner never starts it); the process itself is the `record` command, like `live` is for MLB games.

## 3. Decisions (ADRs 145 to 147, all "Proposed" until the owner confirms in task 0.1)

1. **Own command, own journal, shared record container (ADR 145).** `baseballpy record markets`, separate from
   `baseballpy live`, so a market problem never stops game capture and the other way round. The journal reuses the
   proven container of `core/responselog.py` (header with sizes and crc32, zstd frames, torn tail cut on start) with a
   new record kind: arrival stamp (us), connection id, connection sequence number, direction, channel, raw payload
   bytes. Rejected: reusing the HTTP answer record unchanged (url/status/etag are meaningless for a message); one
   journal for all sockets (a torn write holds back all feeds; replay needs to demultiplex).
2. **Group commit, not fsync per message (ADR 145).** The MLB journal fsyncs every record (a few per second). Markets
   can send hundreds of messages per second on a busy night. Frames are flushed when 100 ms or 256 messages have
   passed, whichever first; the loss window after a hard crash is therefore at most that, and is stated in the docs.
   The arrival stamp is taken *before* the message is queued, never at flush time. UNVERIFIED rates: measured in
   task 7.2; the numbers go here.
3. **`websockets` library (ADR 146).** Pure Python, asyncio, handshake `additional_headers`, protocol pings and
   automatic pong, wide use. Considered: `aiohttp` (banned, a second HTTP stack), `httpx-ws` (young, extra layer
   over httpx), `picows` (fast, C extension; speed is not our limit at these rates, wheels on Windows uncertain).
   New dependency rules apply: change, ADR, `TOOLING.md` row, reference excerpt (task 3.2).
4. **One arrival clock (ADR 147, request R4).** See section 4.
5. **Journal, then parse.** A message is appended before it is decoded; a message that fails to parse goes to the
   dead-letter quarantine (AGENTS.md section 7) *and* stays in the journal. The journal is the truth; typed tables
   are rebuilt from it and must be identical on every rebuild (section 15).
6. **Read-only by construction.** The Kalshi socket accepts only the commands `subscribe`, `unsubscribe`,
   `update_subscription` and `list_subscriptions` (UNVERIFIED names; the allowlist is written from the doc in task
   2.2) and Polymarket only the subscription messages and `PING`. A test fails when any other message type is ever
   sent, and when the module imports an order route. The key may be a read-only key; the docs tell the owner to
   create one.
7. **No key in the repo or the data.** The handshake headers are built in memory by `signing.py` from the existing
   `KalshiConfig` (environment, read in `core/config.py` only). Logs, audit records, the journal and quarantine never
   contain the key id, the signature or the private key (a test greps every file the recorder writes against fake
   key values). `.gitignore` and a secret-scan test cover the PEM pattern.

## 4. One clock (R4, ADR 147)

- `ArrivalClock.now_us()` returns UTC microseconds. It is computed as `anchor_wall_us + (perf_counter_ns() -
  anchor_mono_ns) // 1000`: monotonic inside a run (no jumps when Windows adjusts the wall clock), strictly
  non-decreasing, and the same call is used for market messages and MLB poll answers. A `ClockSource` Protocol lets
  tests use a fake.
- **Start-up check.** Before recording, query an NTP server with one SNTP request (48-byte UDP packet, stdlib
  `socket`, about 25 lines; no new dependency; `ntplib` was considered and rejected as a package for one packet).
  Several servers, median offset. The audit record `clock_check` carries offset_ms, round trip, server and verdict.
  Warn above 100 ms; `--require-clock-check` (default on for `record`) refuses to start above 250 ms. The offset is
  logged and stored in the journal header, never silently applied: stamps stay the machine's clock, so a replay is
  identical; the header lets an analysis correct them.
- **Re-check** every hour of a run; a drift change above 50 ms is logged.
- **Provider stamps are kept as data.** Every provider timestamp (message time, MLB `metaData.timeStamp`, play-end
  time) is stored as written beside our arrival stamp. Delay = arrival minus provider time, and only valid when the
  clock check passed.
- **MLB side.** The live journal already stamps `fetched-at` per answer (ADR 138). Task 1.3 checks its resolution
  and source; if it is below microseconds or not the shared clock, the journal switches to `ArrivalClock` with a
  record-format version bump (old journals stay readable). The stamp must be taken when the response arrives, not when
  it is parsed.
- **Time-join test (R4 Done-when).** Replay a recorded MLB game journal and a market journal, put both in DuckDB and
  join with an `ASOF JOIN` on the arrival stamp; the test asserts the row count and a few known pairs. The join itself
  is documented in `docs/QUICKSTART.md` as SQL; no joined dataset is built here (the market-to-game link is mlbpy's
  `game_index`).

## 5. Failure handling

| Failure | Behaviour |
|---|---|
| Socket closes or errors | reconnect with exponential backoff and jitter (tenacity), new connection id, gap marker written; subscriptions are re-sent |
| No message for N seconds | Kalshi: no ping seen in 30 s; Polymarket: no `PONG` within 2 pings; N is per socket, quiet markets are not an error as long as the heartbeat answers. The watchdog reconnects |
| Sequence gap (Kalshi order-book `seq`, UNVERIFIED) | write a `gap` marker row, unsubscribe and resubscribe to get a fresh snapshot, count it in the audit record |
| Polymarket has no sequence | after every reconnect take a REST book snapshot (`GET /book`, UNVERIFIED route) and journal it as a snapshot record, so every gap is bounded by two stamps |
| Parse failure | quarantine plus journal (section 3.5) |
| Slow disk | bounded queue (about 1,000 messages); when full the socket reader waits, never drops silently; a high-water mark is audited |
| Server rate-limit / too many subscriptions | the planner splits across sockets within the documented limits (UNVERIFIED), audited |
| `Ctrl-C` | flush the group commit, close sockets, write a final audit record |
| Two recorders | OS file lock per source name (`kalshi-ws`, `polymarket-ws`), separate from the REST host lock of ADR 72 (Kalshi REST and websocket share a host name; a download must not block a recorder) |

## 6. Typed datasets (names provisional; columns come only from probes, task 2.1 and 2.2)

Every table carries the common columns `arrival_us` (timestamp[us, UTC]), `connection_id` (string), `conn_seq`
(int64), `provider_ts` (as written by the provider), and `_extras` (anything not typed yet, so nothing is lost).

| Dataset | One row is | Source channel |
|---|---|---|
| `kalshi.ws_ticker` | one ticker update | `ticker` |
| `kalshi.ws_trades` | one trade message | `trade` |
| `kalshi.ws_book_events` | one snapshot or delta line | order-book channel (if the key allows) |
| `polymarket.ws_price_changes` | one price level change | market channel |
| `polymarket.ws_last_trades` | one last-trade message | market channel |
| `polymarket.ws_book_snapshots` | one book snapshot | market channel and REST snapshot after reconnect |
| `polymarket.ws_sports` | one score or status message | sports channel |
| `<source>.ws_gaps` | one gap or reconnect marker | recorder |

Keys: `(connection_id, conn_seq)` is unique per table (asserted). Registered through the dataset registry so views
(`kalshi_ws_ticker`, ...) and the generated docs come from it. Written as committed segments (commit line of ADR 95)
so a DuckDB query sees rows while the recorder runs; no mid-run edits of committed data.

## 7. Verification plan

1. Unit tests with an in-process fake websocket server (`websockets.serve` on localhost; no external network, per
   AGENTS.md 9.4): normal flow, drop and reconnect, silence, gap marker, parse failure, slow sink, `Ctrl-C`.
2. Replay equality: rows rebuilt from a journal equal the rows the live run wrote.
3. Property tests (`hypothesis`) for the record container and the normalizers on arbitrary bytes and unknown fields.
4. Secret and read-only tests (section 3.6, 3.7).
5. **Plumbing run now, in the offseason:** one hour against real markets (Polymarket needs no key; Kalshi with the
   owner's key). Other sports are live in November, so rates, reconnects and sizes get measured before February.
6. **MLB run in February to March 2027:** spring-training games first (Kalshi has a `KXMLBSTGAME` series), then
   Opening Day; the clock check, the delay between provider stamps and arrival, and the Kalshi-versus-feed lag
   (the historical 4.6 s number) are measured and written here.

## 8. Order of work and the February 2027 deadline

0 (owner: confirm ADRs, create key) -> 1 clock (no key needed) -> 2.1 Polymarket probe -> 3 journal and `core/ws.py`
-> 4.1 and 4.2 Polymarket recorder (first real hour, no key) -> 2.2 and 4.3 Kalshi (when the key exists) -> 5 typed
tables -> 6 time join -> 7 CLI and live runs -> 8 close. Polymarket first because it needs no key; the clock and
journal first because everything else sits on them.

## 9. Open questions

- Does Kalshi's key level allow order-book channels for a read-only key? (task 2.2)
- Message timestamps from either provider: present? resolution? (task 2.1, 2.2)
- Subscription limits per socket. (task 2.1, 2.2)
- How much disk per game night? Measured in 7.2; a retention and compaction rule for finished journals is a later change.

## Evidence log
(empty: filled while tasks 2.1, 2.2, 7.2 and 7.3 run)

## Evidence log: slice 1.1-1.2 (2026-11-18)
- `core/clock.py` written by Gemini 4 Hydrogen (high) from a brief, then reviewed read-only by Gemini 4 Hydrogen. The review found
  real defects (spoofable reply: no nonce or peer check; missing leap, stratum, zero receive time and negative round trip
  checks; broadcast mode accepted; round trip measured on the OS wall clock; config limits missing). All fixed in a second pass.
- Real check on this PC: `check_clock(ClockConfig())` gave verdict ok, offset 16.4 ms, round trip 10.7 ms (time.google.com).
- Open item kept for slice 4: the hourly re-check loop itself (helper `drift_changed` and settings `recheck_interval_s`,
  `drift_warn_ms` exist).
- Slice 1.3: the live journal's `fetched_at` already had microsecond ISO text but came from `datetime.now()` inside the
  write thread (after thread scheduling). It now comes from `get_clock().now_us()` taken when the answer returns, in the same
  ISO format, so no record-format version bump was needed and old journals read unchanged. Limit: the stamp is taken after
  `HttpClient.get` returns (retries included); a stamp inside the client would be earlier by the decode time only.
- Slice 2.1 (2026-11-18): Polymarket probed live. Verified: no key; subscribe frame; `book`, `price_change`, `last_trade_price` shapes;
  provider timestamp in milliseconds; no sequence number (content `hash` only); `PING` answered by `PONG`; 500 asset ids on one socket
  accepted; later `subscribe` operation works; sports channel needs no subscribe and has no timestamp; 100 messages per second for
  six busy markets (about 3.8 MB a minute, so a busy day of many markets needs the group commit and compression of section 3).
  Details in `docs/sources/polymarket.md` and `docs/polymarket_ws_probe.json`.
- Slice 3 (2026-11-18): `core/marketjournal.py` (writer, reader, `new_connection_id`) and `core/ws.py` written by Gemini 4 Hydrogen (tests first,
  then code), then reviewed read-only by Gemini 4 Hydrogen. The review found and these were fixed: a failed write left a half frame in front of
  later records (now the frames go back to the queue and the file is cut back); an `fsync` failure could write the same records twice (now
  not queued again); stamp and sequence were taken under different locks (now one lock) and the disk write held that lock (now a second lock);
  a quiet socket kept up to 255 records for ever (an append now also flushes a record older than 100 ms, and the recorder calls
  `flush_if_due` on a timer); unbounded pending bytes (flush at 4 MiB); the frame size field is not covered by the crc (a size above 1 GiB
  ends the replay instead of allocating it); a new journal file is created exclusively (`xb`). Known and accepted: `read_market_journal`
  reads a file whole (fine for one connection's journal per day at about 4 MB a minute; a streaming reader is a task if a replay of a very busy
  day needs it).
- Reconnect policy: the `websockets` library's own exponential backoff with jitter (`core.ws.reconnect_delays()`), so no
  hand-written retry loop; `core/ws.py` is the only importer (architecture test).
- Slice 4.1 (2026-11-18): generic engine `core/recorder.py` (no provider names; `SocketSpec` carries everything provider-specific) and its tests were
  written by Gemini 4 Hydrogen (tests first, then code, 17 of 17 green first time), then reviewed read-only by Gemini 4 Hydrogen. The review found
  and these were fixed with tests (`tests/test_market_recorder_hardening.py`): a failing send or flush inside the task group escaped the reconnect
  handler and would have stopped every socket; a leaked recv task; a close that could skip the final flush on a second cancel; a socket leaked when
  stop raced the connect; a quiet protocol-ping socket killed by the silence watchdog (the limit is now optional); a frame received together with stop
  was dropped; wrong gap stamps after heartbeats; the backoff reset by frames that fail the check. Stable over three repeated runs.
  The ForbiddenSend rule (fail closed: the default allowlist denies everything) and "no secret anywhere" are tested.
- Slice 4.2 (2026-11-18): `sources/polymarket/ws.py` (market and sports `SocketSpec`s, allowlist, frame checks, REST book snapshot, planner
  `select_tokens` and `fetch_open_events`) written by Gemini 4 Hydrogen, reviewed read-only by Gemini 4 Hydrogen; fixes: one socket holds at most the
  verified 500 tokens (`market_specs` shards), snapshot bodies are validated and a REST outage does not stop the socket, tz-aware planner window,
  stricter allowlist, bounded snapshot worker pool, more recorder-level tests. **Live smoke (real Polymarket, 45 s, 30 busy tokens plus sports):**
  3,751 market messages and 49 sports messages, 9 frames sent (1 subscribe, 8 `PING`), 0 quarantined, stamps non-decreasing, journals 1.5 MB
  (market) and 11 KB (sports). Known limit: on a reconnect the snapshot requests run before reading resumes (fine at tens of tokens; revisit if a
  night with hundreds of tokens shows a dropped socket).
- Slice 2.2 (2026-11-18): Kalshi probed with the owner's key (read-only commands, nothing secret printed or saved; a scan of the three new files for the
  env-file values and PEM markers found nothing). Verified: signed handshake accepted; `ticker`, `trade`, `orderbook_delta` all open to this key; `seq` per `sid`
  on trade and order book (none on ticker); provider times `ts_ms` and `sending_ts_ms`; `list_subscriptions` works. Order-book traffic is heavy (771 delta frames in
  45 s on two markets), so the recorder keeps order-book subscriptions to the markets of today's games. Details in `docs/sources/kalshi.md`.
- Slice 4.3 (2026-11-18): `sources/kalshi/ws.py` (three sockets per ticker shard: ticker, trade, order book, so each has one `sid` and one `seq` space;
  the signer is called again on every connect; a fail-closed allowlist of the four read-only commands and three channels; `select_tickers` and
  `fetch_open_markets`) written by Gemini 4 Hydrogen, reviewed read-only by Gemini 4 Hydrogen (no high findings; fixed: `update_subscription` needs `sids`
  and a known action, ids must be positive, padded tickers are refused, no tickers gives no sockets). **Live smoke with the owner key (real Kalshi, 45 s, 6 busy
  markets):** 108 ticker, 7 trade and 1,712 order-book frames, 0 gaps, 0 quarantined, nothing sent but 3 subscribe frames, and a byte search of every output
  file for the env-file values and PEM markers found nothing. The key's scope (read-only or not) was not checked.
- Slice 7.1 (2026-11-18): `cli_record.py` (`baseballpy record markets`, `record replay`) written by Gemini 4 Hydrogen, reviewed read-only by Gemini 4 Hydrogen.
  Fixed after review: a failed hourly clock re-check or audit write no longer ends the watcher or hides the run result; the planning extractors use the
  caller's HTTP client; the REST host locks taken while planning are given back before hours of recording (so `ingest` can run beside it); `replay` streams
  one file at a time and rejects unpadded dates. `doctor` now hides secret environment values and shows whether a Kalshi key is usable. **Live runs (real sites, scratch lake):**
  Polymarket 45 s (300 tokens plus sports): 25 messages in the offseason, 0 gaps, 0 quarantined; Kalshi 40 s (100 tickers per channel): 30 ticker, 2 trade,
  660 book frames, 0 gaps, 0 quarantined; a byte search for the key id found nothing; `record replay` read the journals back and wrote JSON lines.
  **Found:** this PC's clock is about 1.5 s off (all three time servers agree), so the start-up check refused to record, as designed; the smoke runs used
  `--no-require-clock-check`. Fix the Windows time sync before the one-hour run. Not yet: typed tables from the journal (5.x) and the replay-equals-live test (7.2).
- Slices 5.1-5.2 (2026-11-19): typed tables from the journals. `core/marketnormalize.py` (one generic engine), the table definitions in
  `sources/kalshi/ws_tables.py` and `sources/polymarket/ws_tables.py`, `core/marketsegments.py` (one Parquet file per journal and table, replaced whole and atomically,
  so a re-run or a crash never double counts) and `baseballpy record convert` (also refreshes the DuckDB views and writes an audit record). Nine datasets: Kalshi
  `ws_ticker`, `ws_trades`, `ws_book_events`, Polymarket `ws_price_changes`, `ws_last_trades`, `ws_book_snapshots`, `ws_sports`, and a `ws_gaps` per source. Written by Gemini 4 Hydrogen,
  reviewed read-only by Gemini 4 Hydrogen. Real data found what the fixtures hid: Polymarket sends `"last_trade_price": ""` in book frames (an empty number is now a null, not a rejection);
  one bad book in a list frame no longer costs the good books. Fixed after review: duplicate `row_index` for several fan-out items in one list frame, odd JSON shapes (unhashable
  `type`, huge numbers) are rejected instead of crashing, one quarantine file per journal and run (not per frame), the journal is converted in chunks of 20,000 records, a retrying delete for stale segments
  on Windows, strict `YYYY-MM-DD` dates. **Real journals from the live smoke runs converted with 0 rejected frames** (Kalshi 689 rows, Polymarket 323 rows).
  Decisions: the provider time column is `provider_ts_ms` (epoch milliseconds, int64) in every table, not text as first drafted. Known limits: Kalshi `yes_dollars_fp`/`no_dollars_fp` level lists
  (seen in the probe, absent in the one empty snapshot we kept) stay in `_extras` until a real non-empty snapshot is stored as a fixture; unknown keys inside a Polymarket book level are not kept
  (the whole frame is still in the journal); `verify-roundtrip` coverage is task 5.3 (B-513); the whole journal is still read into memory before chunking (about 12 MB per minute at the probed rate; revisit with the one-hour run).
- Slice 6.1 (2026-11-19): `tests/test_market_time_join.py` and the "Joining a Live Game and a Live Market by Time" section of `docs/QUICKSTART.md`
  (the test runs the SQL that is in the doc, between two markers, so they cannot drift apart). A small game (`baseballpy live --jsonl` lines) and a Kalshi market journal with known arrival
  times are joined with a DuckDB `ASOF LEFT JOIN`: one row per game event, the last trade at or before it, its exact age in microseconds, and `NULL` before the first trade. **Found:** the lake table
  `game_live_events` keeps only the feed's own times (`start_time`, `end_time`); our arrival stamp `received_utc` is in the `--jsonl` file and in the journal but is not a column of the table,
  because the table shares the schema of the finished-game table. The doc therefore joins from the JSONL file. Candidate follow-up: a `received_utc` column on the live table (needs a schema change and an ADR).
  **A finished game as a backtest (provider clocks, one game, a sample and not a result):** Phillies at Mets, 20 Sep 2026 (gamePk 823570): MLB gives 79 plays with end times and 528 time-stamped feed updates;
  Kalshi still serves all 5,782 trades of the home market (1.3 a minute over the 3 days it was open). Joined by time, the price moved on average 4.6 cents in the 30 seconds *before* the recorded end of a scoring play
  (1.0 cent for other plays), so the market was ahead of MLB's play-end stamp; the last pitch's end time equals the play end time in this feed. Needs many games and the feed's real arrival time (task 7.3) before it means anything.
  Research on how others do this: Betfair records the real stream and replays the files (flumine simulation, PRO files); PredictionMarketBench replays recorded Kalshi books and trades; hftbacktest and NautilusTrader replay by exchange time
  with modelled latency; Polymarket keeps no old order books and Kalshi none for books, so a book replay needs our own recording. The test clock also confirmed on 2026-11-19: the Windows clock is now within 10 ms.
- Research on existing tools (2026-11-19, request from the owner: do not reinvent the wheel; ADR 150). **Official documentation:** Kalshi (`docs.kalshi.com`, `asyncapi.yaml`, the websocket quick start; a historical-data guide with the cutoff route we already use) and Polymarket (`docs.polymarket.com`, `asyncapi.json`, the market-channel page). Our message fields match both specs for Kalshi `ticker`, `trade` and `orderbook_*`, and for Polymarket `book`, `price_change` and `last_trade_price`; our sports URL equals the SDK's. **Gaps the specs showed:** Polymarket sends `best_bid_ask`, `new_market` and `market_resolved` only when the subscribe frame has `custom_feature_enabled` (we never send it and our send allow-list refuses it), and `tick_size_change` has no table; Kalshi has a public `market_lifecycle_v2` channel (open, close, settle, determination times, metadata) we do not record; the Kalshi book delta also carries `client_order_id` and `subaccount` (kept in `_extras`). All of this is task 5.4. **Official Python packages:** Polymarket `polymarket-client` 0.20 (MIT; market, sports and user streams with typed events; pins `websockets<16` and `pyarrow<22`, pulls `eth-account`; parses into models) and `py-clob-client-v2` (trading); Kalshi `kalshi_python_sync` 3.36 (OpenAPI-generated, REST only, Python 3.13 and up, proprietary licence field) and the old `kalshi-python`. Not adopted as runtime dependencies (ADR 150); read as field-list oracles in a scratch environment. **Third-party:** `kalshi-sdk` (MIT, 13 channels, local order book with sequence-gap recovery, no recording), `pykalshi` (client), `pmxt` (REST through a hosted service), `ibalgo/PM-Orderbook-Data-Collection` (a plan, partitioned Parquet by exchange, date and market), the Polymarket microstructure study (hourly Parquet of raw messages, 30 billion events; it did not store trades and could not separate collector delay from trader latency, which is why we keep two clocks and the raw frames). **Replay and backtest practice:** Betfair historic stream files replayed by `flumine`; `hftbacktest` and NautilusTrader replay by exchange time with modelled latency; PredictionMarketBench replays recorded Kalshi books and trades. Nobody we found records raw frames, replays them and joins them to a live game clock, so that part stays ours.
- Slice 5.4 (2026-11-19): gaps found against the official specs, closed (ADR 150, proposed). `tests/test_market_spec_contract.py` compares the leaf field names of the Kalshi and Polymarket AsyncAPI messages
  (`tests/fixtures/market_ws/asyncapi_fields.json`, extracted 2026-11-19) with the typed columns of the `ws_*` tables: every spec field is a column or is listed as kept in `_extras` on purpose, and a key we do not type inside a
  list of book levels fails the test. Polymarket subscribe frames carry `custom_feature_enabled: true`; new tables `ws_best_bid_ask`, `ws_tick_size_changes`, `ws_new_markets`, `ws_market_resolved` (and a `list<string>` column type in the
  normalizer); Kalshi gets one global socket `kalshi-lifecycle` (channel `market_lifecycle_v2`, no ticker list, so it carries every Kalshi market) with table `ws_market_lifecycle`; its `seq` is gapless per `sid` (1..389 in a real journal) so
  gap detection covers it. Written by Claude, reviewed read-only by Gemini 4 Hydrogen; fixed after review: the Kalshi send allow-list raised `TypeError` on unhashable channel items, the CLI count table was wrong with sharded tickers, and three weak spots of
  the contract test (the typed-column prefix rule hid fields inside a list of structs; stale allow-list entries were not flagged). Known limit: for a table that fans out a list the test cannot tell a parent field from an item field with the same name.
  **Live run (real sites, scratch lake, 150 s, NBA and NHL tonight):** Polymarket 16,779 messages and Kalshi 2,126 on 9 sockets, 0 gaps, 0 quarantined; converted: `ws_best_bid_ask` 4,724 rows, `ws_new_markets` 120 (every new market on the exchange, mostly 5-minute crypto),
  `ws_market_lifecycle` 380 (created 95, determined 99, close date updated 99, deactivated 84, settled 3), `event_lifecycle` frames stay in the journal. **Checked live:** without the flag no `best_bid_ask` or `new_market` arrives in 100 s; with it both do.
  Not seen in 150 s: `tick_size_change` and `market_resolved` (rare); their tables are tested with the official spec examples. Rates: best bid/ask alone is about 30 rows a second on 2,000 tokens, so the one-hour size numbers (task 7.2) must be measured with it on.

## Evidence log: slice 7.2 soak (2026-11-19, 18:45 to 23:15 ET, 16,200 s, owner machine)

Replaces the offseason one-hour run: NBA, NFL and NHL markets were live, so the sockets carried real traffic.

- **Volume.** Kalshi 9.69M messages (about 600 per second; `book` 9.09M, `trade` 322k, `ticker` 185k, `lifecycle` 92k).
  Polymarket 10.0M messages (about 620 per second; `price_changes` 13.6M rows, `best_bid_ask` 3.17M rows).
  Journals take about 6.2 GB for the run (zstd), typed Parquet about 0.6 GB.
- **Loss.** Kalshi 1 gap (lifecycle socket reconnected once); Polymarket 7 gaps on one socket (8 connections).
  0 quarantined frames, 0 unreadable journals. Queue high water 913 of the queue, so the reader never had to drop.
- **Typed tables.** `record convert` produced 9.69M Kalshi and 16.8M Polymarket rows. `ws_tick_size_changes` (1,692)
  and `ws_market_resolved` (140) got rows, which the 150 s smoke run did not.
- **Replay.** A second `record convert --source kalshi` gave identical row counts and an identical content hash for
  `ws_trades`, `ws_ticker` and `ws_market_lifecycle`.
- **Clock.** The Windows Time service was stopped; the offset grew from +182 ms to +408 ms during the run. The recorder
  only logged it, as designed (ADR 147), but arrival times carry that error, so this run is not good for lag studies.
- **Faults found, not fixed.** The Polymarket sports socket failed to plan at start (`HostBusyError`); 104 REST book snapshots
  after reconnects failed with HTTP errors; the cause of the 7 Polymarket reconnects is not known.

## Evidence log: soak 2 (2026-11-21, 18:30 to 22:30 ET, 14,400 s, owner machine)

Today's NBA and NHL games. Three recorders: Kalshi (NBA + NHL series, 34 markets), Polymarket NBA (1,500 tokens on 3
sockets, no sports socket) and Polymarket NHL (360 tokens plus the sports socket), started 45 s apart.

- **Kalshi.** 7.34M messages, 0 gaps, 0 rejected. Converted rows equal messages minus one header per journal
  (`ws_ticker` 144,374 of 144,375 messages).
- **Polymarket NBA.** 20.6M messages, 20 gaps (14 on `market-0`, 1 on `market-1`, 5 on `market-2`). Close reasons now
  logged (ADR 150 follow-up, commit 342753b): 7 were `server sent close code 1013 reason 'slow consumer: send buffer
  full'`, 1 was code 1000 `all subscribed assets resolved` (normal), 13 were `connection dropped without a close frame`.
  The two busiest sockets reached the 1,000 item queue limit. **Cause: our reader is too slow on busy sockets, so the
  server drops us.** Fix needed: read faster (batch the journal writes) or put fewer tokens on a socket.
- **Polymarket NHL.** The recorder crashed after about 3 hours with `HostBusyError` for `clob.polymarket.com` (a second
  baseballpy process holds the host lock). Staggering starts only avoids the failure at plan time; it can also happen later.
- **Clock.** Offset moved from -10 ms to +169 ms in 3 hours (about 57 ms per hour) although Windows Time reported Running.
  The drift is steady and not caused by the mesh network (RTT 20 to 35 ms). Arrival times of this run carry up to 170 ms error.
- **Conversion.** Kalshi 7,341,672 rows; Polymarket 56,255,777 rows (includes older journals still on disk);
  0 journals unreadable. Not yet done: replay-hash comparison for this run.
- **Disk.** Free space fell to 2.1 GB at the end. Soak 1 journals (about 6.4 GB, 54 files) were copied to
  the homelab, verified by SHA-256 of every file, then removed locally (8.3 GB free). Since 2026-12-03 they are in the
  homelab data folder (`docs/agents/DATA_LOCATIONS.md`), under `raw/`.

## Evidence log: slice 5.5, the reconnect stall (2026-12-03)

- **Root cause, from the soak 2 journals** (`~/.baseballpy/raw/polymarket/_market_ws`): every reconnected market socket
  read its first live message 11 to 13 s after the subscribe (the time to fetch 420 to 498 REST books), and 14 of those
  connections ended 13 to 16 s after the subscribe. Long-lived first connections read after 0.5 s. So one drop started
  a loop (up to 9 reconnects on `market-0`).
- **Fix:** ADR 151, the snapshot runs beside the read loop. Test:
  `test_live_messages_are_read_while_the_snapshot_is_still_running` (failed before, passes after).
- **Live check** (500 NBA and NHL tokens, 90 s, one forced reconnect): first live message 0.60 s after the subscribe,
  the 500 snapshots finished at 12.2 s, queue high water 541 of 1,000, 36,094 live messages on the second connection.
- **Read speed, local replay of real payloads** (mean 615 bytes, 3 sockets, test server in the same process):
  180,000 messages in 17.0 s (10,575 msg/s), queue high water 246. Not changed.
- **Not proven:** why the *first* drop of a burst happens (the two busiest sockets peaked near 9,000 to 11,000 msg/s
  each). The next long recording shows whether single drops remain.

## Evidence log: slice 5.6, the second-recorder crash (2026-12-03)

- **Cause** (traceback in the soak 2 log): the reconnect snapshot asked `clob.polymarket.com` while another recorder
  process held the host lock; the `HostBusyError` was not caught and ended all sockets of that process.
- **Fix:** ADR 152. `test_a_failing_snapshot_is_audited_and_recording_continues` reproduced the crash before the fix
  and passes after it.
- **Not run live:** two recorders side by side were not repeated.

## Evidence log: soak 3 (2026-12-03, 20:57 to 23:27 ET, 9,000 s, owner machine, with ADR 151 and 152)

- All three recorder processes ran the full time without a crash.
- **Polymarket NBA** (1,500 tokens, 3 sockets): 10.5M messages, 6 reconnects: 3 `slow consumer: send buffer full`, 3
  normal (`all subscribed assets resolved`). No reconnect loop. Soak 2 had 20 in 240 min.
- **Polymarket NHL** (338 tokens plus sports): 7.6M messages, 0 gaps.
- **Not exercised:** no snapshot failed, so the ADR 152 path was not tested live.
- **Still open:** four sockets reached the 1,000 item queue limit, so the reader still stalls at times.
- **Kalshi:** ticker, trade and book 0 gaps (4.4M book messages). `lifecycle` had 296 false sequence gaps: the
  `milestone_updated` frame carries `seq` but is not in `_SEQUENCED_TYPES` (`sources/kalshi/ws.py`). Not fixed.
- **Clock:** +74 ms to over +181 ms in 2 h (Windows PC).
- **Not done:** tonight's journals are not converted (2.4 GB free).

## Evidence log: 5.7, lifecycle sequence and tables (2026-12-04, homelab)

- Re-reading every lifecycle journal: counting all frames that carry `seq`, no connection lacks a number. Every gap the
  old code flagged was a frame it did not count (`milestone_updated`).
- Official spec (`asyncapi.yaml`): the channel also sends `milestone_updated` and `event_fee_update`; all have `seq`.
- Converting the 2026-12-04 journals: 0 unreadable; `ws_market_lifecycle` 48,749, `ws_event_lifecycle` 307,
  `ws_milestones` 723 rows, equal to a plain JSON count of the same frames.
- Live, 360 s: the lifecycle socket kept one connection, 48 messages, no gap.
- **Not verified:** no `event_fee_update` has been seen live (its table is tested with the official example), and the
  short run is not proof that a milestone update arrived during it.
