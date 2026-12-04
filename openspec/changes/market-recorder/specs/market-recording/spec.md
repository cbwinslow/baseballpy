## ADDED Requirements

### Requirement: Every Websocket Message Is Journalled With Its Arrival Stamp Before It Is Parsed
The recorder MUST stamp each message with `ArrivalClock.now_us()` at the moment it is received (before queueing,
decoding or parsing), and append it to the journal of its connection with the stamp, the connection id, the connection
sequence number, the channel and the raw bytes. Frames MUST be flushed when 100 ms or 256 messages have passed. A
record cut short MUST be removed with a warning when the journal is opened; a restart MUST use a new connection id.

#### Scenario: Stamp first, whole records, new connection id after a restart
- **WHEN** a fake server sends messages, the last journal record is cut in the middle, and the recorder is started again
- **THEN** each stored stamp was taken before the message was decoded, the cut record is dropped with a warning, no connection id is reused, and the layout audit reports nothing
- Will be verified by `tests/test_market_journal.py::test_the_arrival_stamp_is_taken_before_queueing`, `tests/test_market_journal.py::test_a_torn_last_record_is_cut_and_logged` and `tests/test_market_journal.py::test_a_restart_uses_a_new_connection_id`.

### Requirement: A Dropped Or Silent Connection Is Re-Established And The Gap Is Recorded
The recorder MUST reconnect with jittered exponential backoff after a close or an error, re-send its subscriptions,
and write a gap marker row with the stamps before and after the gap. A socket that shows no heartbeat within its
limit MUST be treated as dropped. A detected sequence gap MUST write a marker and resynchronize the subscription.

#### Scenario: Drop, silence and gap
- **WHEN** the fake server closes the socket, then stops answering heartbeats, then skips a sequence number
- **THEN** each event produces a gap marker, the recorder is connected again each time, the subscriptions are sent again, and no message received after the gap is lost
- Will be verified by `tests/test_market_recorder.py::test_a_dropped_socket_reconnects_and_writes_a_gap_marker`, `tests/test_market_recorder.py::test_silence_triggers_the_watchdog` and `tests/test_market_recorder.py::test_a_sequence_gap_resubscribes_and_writes_a_marker`.

### Requirement: A Snapshot After A Reconnect Does Not Delay The Live Feed
The recorder MUST read and journal live messages while the REST snapshot of a reconnected socket is still being
fetched, and MUST cancel the fetch when that connection ends.

#### Scenario: Slow snapshot
- **WHEN** a reconnected socket's snapshot has not returned and the server sends messages
- **THEN** those messages are journalled at once, and stopping the recorder cancels the unfinished snapshot
- Verified by `tests/test_market_recorder.py::test_live_messages_are_read_while_the_snapshot_is_still_running`.

### Requirement: A Failed Snapshot Never Stops The Recording
A reconnect snapshot that raises MUST be logged and written to the audit log with the error, and the socket MUST
keep recording. The live feed sends full books on subscribe, so the REST snapshot is only an extra.

#### Scenario: Snapshot raises
- **WHEN** the snapshot of a reconnected socket raises
- **THEN** later live messages are still journalled and a failed `ws_snapshot` audit event names the error
- Verified by `tests/test_market_recorder.py::test_a_failing_snapshot_is_audited_and_recording_continues`.

### Requirement: Every Sequenced Message Counts And Reaches A Table
A Kalshi frame that carries a `seq` MUST count toward the sequence check whatever its type, so a message type is never taken for a gap. Every message of a recorded channel in the official spec MUST reach a typed table.

#### Scenario: The lifecycle channel
- **WHEN** an event, milestone or fee-update frame, or a frame of an unknown type with a `seq`, arrives
- **THEN** it counts toward the sequence, and each spec message becomes a row of its table
- Verified by `tests/test_market_spec_contract.py::test_every_lifecycle_channel_message_is_counted_and_reaches_its_table` and `tests/test_market_spec_contract.py::test_an_unknown_message_with_a_seq_still_counts`.

### Requirement: The Recorder Is Read-Only And Holds No Secret
The recorder MUST send only subscription management messages and heartbeats, MUST NOT import any order route, and
MUST NOT write the key id, the signature or the private key to the journal, the audit log, the quarantine, logs or
tables.

#### Scenario: Nothing but subscriptions leaves, no secret is written
- **WHEN** a recording run with fake key values completes
- **THEN** every message sent is on the allowlist, no file the run wrote contains the fake key id, signature or key text, and no order route is imported
- Will be verified by `tests/test_market_recorder.py::test_only_allowlisted_messages_are_sent`, `tests/test_market_recorder.py::test_no_secret_reaches_any_file` and `tests/test_market_recorder.py::test_no_order_route_is_imported`.

### Requirement: A Journal Replays Into The Same Typed Rows
`record replay` MUST run the recorder's own normalizers on a journal and give the same typed rows, in the same order, as
the live run wrote; it MUST write nothing to the lake unless asked. Messages that fail to parse MUST be in the
quarantine and still in the journal. The key `(connection_id, conn_seq)` MUST be unique in every table.

#### Scenario: Same rows from the journal
- **WHEN** a journal from a fake run is replayed
- **THEN** the rows equal the live rows, the key is unique, unknown fields are kept in `_extras`, and a bad message is in the quarantine and in the journal
- Will be verified by `tests/test_market_normalize.py::test_a_replay_gives_the_same_rows`, `tests/test_market_normalize.py::test_the_key_is_unique` and `tests/test_market_normalize.py::test_a_bad_message_is_quarantined_and_journalled`.

### Requirement: Game Events And Market Messages Join By Time On One Clock
The live MLB journal and the market journal MUST carry arrival stamps from the same `ArrivalClock` (microseconds, UTC),
and a recording run MUST log a clock check against network time before the first message. A run MUST refuse to start
when the offset is above the refuse threshold unless the check is switched off by option.

#### Scenario: Time join and clock check
- **WHEN** a recorded game journal and a market journal are replayed and joined by arrival time
- **THEN** the join returns the expected pairs, the audit log holds the `clock_check` record, and a start with an offset above the threshold is refused
- Will be verified by `tests/test_market_time_join.py::test_a_game_journal_and_a_market_journal_join_by_time`, `tests/test_arrival_clock.py::test_the_clock_check_is_logged` and `tests/test_arrival_clock.py::test_a_large_offset_refuses_to_start`.
