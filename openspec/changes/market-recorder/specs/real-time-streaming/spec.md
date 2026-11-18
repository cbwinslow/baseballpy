## ADDED Requirements

### Requirement: Live Journal Stamps Come From The Shared Arrival Clock
Each answer in a live game journal MUST carry, as `fetched_at`, the microsecond UTC arrival stamp of the shared
arrival clock (`core/clock.py`, ADR 147), taken as soon as the answer came back and before the write is queued. The
stored text keeps the ISO 8601 format with microseconds, so journals written earlier still read unchanged.

#### Scenario: The stamp is the shared clock's reading
- **GIVEN** a shared arrival clock that returns known microsecond values
- **WHEN** a live game's answers are journalled
- **THEN** each record's `fetched_at` is the ISO text of that clock's reading, in order and without repeats.
- Verified by `tests/test_live_journal.py::test_the_journal_stamp_comes_from_the_shared_arrival_clock`.
