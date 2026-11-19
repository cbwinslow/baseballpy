"""Tests for the market websocket journal (OpenSpec change ``market-recorder``, task 3.1)."""

import json
import logging
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from baseballpy.core.config import LakeConfig
from baseballpy.core.marketjournal import (
    MarketJournalWriter,
    MarketRecord,
    new_connection_id,
    read_market_journal,
)
from baseballpy.layout_audit import audit_layout
from baseballpy.sources import catalog

_CONN_ID_RE = re.compile(r"^\d{16}-[0-9a-f]{6}$")


class FakeClock:
    """Deterministic microsecond clock for tests (satisfies ``ClockLike``)."""

    def __init__(self, start_us: int = 1_700_000_000_000_000, step_us: int = 0) -> None:
        self._now_us = start_us
        self._step_us = step_us

    def peek_us(self) -> int:
        """Return the timestamp the next ``now_us()`` call will produce without advancing."""
        return self._now_us

    def advance(self, delta_us: int) -> int:
        """Advance the clock by ``delta_us`` microseconds."""
        self._now_us += delta_us
        return self._now_us

    def now_us(self) -> int:
        """Return the current timestamp in UTC microseconds."""
        current = self._now_us
        self._now_us += self._step_us
        return current


def test_group_commit_flushes_when_max_messages_reached(tmp_path: Path) -> None:
    clock = FakeClock()
    config = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=3)

    assert writer.pending == 0
    initial_records, initial_size = read_market_journal(writer.path)
    assert len(initial_records) == 1
    assert initial_records[0].kind == "header"
    assert initial_records[0].conn_seq == 0
    assert initial_size == writer.path.stat().st_size

    r1 = writer.append("market", b"msg-1")
    assert writer.pending == 1
    r2 = writer.append("market", b"msg-2")
    assert writer.pending == 2
    assert len(read_market_journal(writer.path)[0]) == 1

    r3 = writer.append("market", b"msg-3")
    assert writer.pending == 0
    records, good_size = read_market_journal(writer.path)
    assert good_size == writer.path.stat().st_size
    assert len(records) == 4
    assert records[1:] == [r1, r2, r3]
    writer.close()


def test_group_commit_flushes_when_max_age_reached(tmp_path: Path) -> None:
    clock = FakeClock(1_700_000_000_000_000)
    config = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(
        config,
        "polymarket",
        clock=clock,
        max_messages=256,
        max_age_us=100_000,
    )

    assert writer.flush_if_due() is False

    clock.advance(10_000)
    r1 = writer.append("market", b"first")
    assert writer.pending == 1

    clock.advance(99_999)
    assert writer.flush_if_due() is False
    assert writer.pending == 1
    assert len(read_market_journal(writer.path)[0]) == 1

    clock.advance(1)
    assert writer.flush_if_due() is True
    assert writer.pending == 0
    assert writer.flush_if_due() is False
    assert read_market_journal(writer.path)[0][1:] == [r1]

    r2 = writer.append("market", b"second")
    clock.advance(50_000)
    r3 = writer.append("market", b"third")
    clock.advance(50_000)  # oldest pending record (r2) is now exactly max_age_us old
    assert writer.flush_if_due() is True
    assert writer.pending == 0
    assert writer.flush_if_due() is False
    assert read_market_journal(writer.path)[0][1:] == [r1, r2, r3]
    writer.close()


def test_the_arrival_stamp_is_taken_before_queueing(tmp_path: Path) -> None:
    clock = FakeClock(1_700_000_000_000_000, step_us=1)
    config = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(config, "kalshi", clock=clock, max_messages=10)

    t1 = clock.peek_us()
    r1 = writer.append("ticker", b"payload-1")
    assert r1.arrival_us == t1

    clock.advance(5_000_000)
    t2 = clock.peek_us()
    r2 = writer.append("ticker", b"payload-2")
    assert r2.arrival_us == t2

    clock.advance(60_000_000)
    flush_time = clock.peek_us()
    writer.flush()

    records, _ = read_market_journal(writer.path)
    assert records[1].arrival_us == t1
    assert records[2].arrival_us == t2
    assert records[2].arrival_us < flush_time
    stamps = [r.arrival_us for r in records]
    assert all(prev <= curr for prev, curr in pairwise(stamps))
    writer.close()


def test_a_torn_last_record_is_cut_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FakeClock(1_700_000_000_000_000, step_us=1)
    config = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(config, "kalshi", clock=clock, max_messages=1)
    writer.append("ticker", b'{"seq":1}')
    writer.append("ticker", b'{"seq":2}')
    good_before_last = writer.path.stat().st_size
    writer.append("ticker", b'{"seq":3}')
    writer.close()

    writer.path.write_bytes(writer.path.read_bytes()[:-5])

    records_torn, good_size = read_market_journal(writer.path)
    assert len(records_torn) == 3
    assert good_size == good_before_last

    with caplog.at_level(logging.WARNING, logger="baseballpy.core.marketjournal"):
        reopened = MarketJournalWriter(
            config,
            "kalshi",
            clock=clock,
            connection_id=writer.connection_id,
            max_messages=1,
        )

    assert any(
        rec.name == "baseballpy.core.marketjournal" and rec.levelno == logging.WARNING
        for rec in caplog.records
    )
    assert writer.path.stat().st_size == good_before_last

    resumed = reopened.append("ticker", b'{"seq":4}')
    assert resumed.conn_seq == 3
    reopened.close()

    records_after, good_after = read_market_journal(writer.path)
    assert len(records_after) == 4
    assert [r.conn_seq for r in records_after] == [0, 1, 2, 3]
    assert [r.kind for r in records_after] == ["header", "message", "message", "message"]
    assert good_after == writer.path.stat().st_size


def test_trailing_garbage_and_bad_crc_stop_replay_and_are_cut(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config = LakeConfig(home=tmp_path)
    assert read_market_journal(tmp_path / "missing.journal.zst") == ([], 0)

    clock = FakeClock(1_700_000_000_000_000, step_us=1)
    writer = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=1)
    writer.append("market", b"first")
    size_after_first = writer.path.stat().st_size
    writer.append("market", b"second")
    size_after_second = writer.path.stat().st_size
    writer.close()

    # Corrupt the last byte of the second message (CRC mismatch).
    corrupted = bytearray(writer.path.read_bytes())
    corrupted[-1] ^= 0xFF
    writer.path.write_bytes(bytes(corrupted))
    records_crc, good_crc = read_market_journal(writer.path)
    assert len(records_crc) == 2
    assert good_crc == size_after_first

    # Re-open cuts back to size_after_first; then append trailing garbage bytes.
    with caplog.at_level(logging.WARNING, logger="baseballpy.core.marketjournal"):
        reopened = MarketJournalWriter(
            config,
            "polymarket",
            clock=clock,
            connection_id=writer.connection_id,
            max_messages=1,
        )
    assert writer.path.stat().st_size == size_after_first
    assert any(
        rec.name == "baseballpy.core.marketjournal" and rec.levelno == logging.WARNING
        for rec in caplog.records
    )
    reopened.append("market", b"second")
    reopened.close()
    assert writer.path.stat().st_size == size_after_second

    writer.path.write_bytes(writer.path.read_bytes() + b"\xde\xad\xbe\xef" * 8)
    records_garbage, good_garbage = read_market_journal(writer.path)
    assert len(records_garbage) == 3
    assert good_garbage == size_after_second

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="baseballpy.core.marketjournal"):
        reopened2 = MarketJournalWriter(
            config,
            "polymarket",
            clock=clock,
            connection_id=writer.connection_id,
            max_messages=1,
        )
    assert writer.path.stat().st_size == size_after_second
    assert any(
        rec.name == "baseballpy.core.marketjournal" and rec.levelno == logging.WARNING
        for rec in caplog.records
    )
    r_next = reopened2.append("market", b"third")
    assert r_next.conn_seq == 3
    reopened2.close()


def test_a_restart_uses_a_new_connection_id(tmp_path: Path) -> None:
    clock = FakeClock(1_700_000_000_000_000, step_us=0)
    config = LakeConfig(home=tmp_path)

    explicit_ids: list[str] = []
    for _ in range(25):
        cid = new_connection_id(config, "polymarket", clock)
        assert _CONN_ID_RE.fullmatch(cid)
        assert cid.startswith("1700000000000000-")
        explicit_ids.append(cid)
        writer = MarketJournalWriter(config, "polymarket", clock=clock, connection_id=cid)
        writer.close()

    assert len(set(explicit_ids)) == 25

    auto_ids: list[str] = []
    for _ in range(10):
        writer = MarketJournalWriter(config, "polymarket", clock=clock)
        assert _CONN_ID_RE.fullmatch(writer.connection_id)
        auto_ids.append(writer.connection_id)
        writer.close()

    assert len(set(auto_ids)) == 10
    assert set(explicit_ids).isdisjoint(auto_ids)


def test_replay_returns_identical_bytes_and_stamps(tmp_path: Path) -> None:
    clock = FakeClock(1_700_000_000_000_000)
    config = LakeConfig(home=tmp_path)
    header_extra: dict[str, object] = {"zeta": 2, "alpha": "ok", "clock_offset_ms": 1.25}
    writer = MarketJournalWriter(config, "polymarket", clock=clock, header=header_extra)

    appended: list[MarketRecord] = []
    specs: list[tuple[str, bytes, str, str]] = [
        ("market", b"", "recv", "message"),
        ("market", bytes(range(256)) + b"\xff\xfe\x80\x81", "recv", "message"),
        ("market", b"M" * (1024 * 1024), "recv", "message"),
        ("market", b"PING", "send", "message"),
        ("", b'{"reason":"silence"}', "recv", "gap"),
    ]
    for idx, (channel, payload, direction, kind) in enumerate(specs, start=1):
        clock.advance(idx * 1_000)
        appended.append(writer.append(channel, payload, direction=direction, kind=kind))
    writer.close()

    records, good_size = read_market_journal(writer.path)
    assert good_size == writer.path.stat().st_size
    assert len(records) == 1 + len(appended)

    header = records[0]
    assert header.kind == "header"
    assert header.conn_seq == 0
    assert header.channel == ""
    assert header.arrival_us == 1_700_000_000_000_000
    decoded_header = json.loads(header.payload.decode("utf-8"))
    assert list(decoded_header.keys()) == sorted(decoded_header.keys())
    assert decoded_header == {
        "connection_id": writer.connection_id,
        "source": "polymarket",
        "started_us": 1_700_000_000_000_000,
        **header_extra,
    }
    assert records[1:] == appended


def test_the_market_ws_folder_is_ignored_by_the_layout_audit(tmp_path: Path) -> None:
    catalog.register_all()
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    start_dt = datetime(2026, 11, 18, 23, 59, 59, 500_000, tzinfo=UTC)
    start_us = (start_dt - epoch) // timedelta(microseconds=1)
    clock = FakeClock(start_us)
    config = LakeConfig(home=tmp_path)

    writer = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=1)
    clock.advance(2_000_000)  # crosses UTC midnight into 2026-11-19
    writer.append("market", b'{"event":"tick"}')
    writer.close()

    expected = config.market_journal_path("polymarket", "2026-11-18", writer.connection_id)
    assert writer.path == expected
    assert writer.path.relative_to(config.raw_root) == Path(
        "polymarket", "_market_ws", "2026-11-18", f"{writer.connection_id}.journal.zst"
    )
    assert writer.path.is_file()
    assert audit_layout(config, ("polymarket",)) == []


@settings(max_examples=50, deadline=None)
@given(
    items=st.lists(
        st.tuples(
            st.text(max_size=64),
            st.binary(max_size=4096),
            st.sampled_from(["recv", "send"]),
        ),
        max_size=30,
    ),
    max_messages=st.integers(min_value=1, max_value=10),
)
def test_round_trip_arbitrary_messages_preserves_fields_and_sequence(
    items: list[tuple[str, bytes, str]],
    max_messages: int,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = LakeConfig(home=Path(tmp))
        clock = FakeClock(1_700_000_000_000_000, step_us=1)
        writer = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=max_messages)
        appended: list[MarketRecord] = []
        for channel, payload, direction in items:
            appended.append(writer.append(channel, payload, direction=direction))
        writer.close()

        records, good_size = read_market_journal(writer.path)
        assert good_size == writer.path.stat().st_size
        assert [r.conn_seq for r in records] == list(range(len(records)))
        assert len(records) == 1 + len(items)
        assert records[0].kind == "header"
        assert records[1:] == appended


@settings(max_examples=50, deadline=None)
@given(
    items=st.lists(
        st.tuples(
            st.text(max_size=24),
            st.binary(max_size=512),
            st.sampled_from(["recv", "send"]),
        ),
        max_size=10,
    ),
    data=st.data(),
)
def test_truncating_at_any_byte_offset_returns_prefix_and_whole_size(
    items: list[tuple[str, bytes, str]],
    data: st.DataObject,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config = LakeConfig(home=root)
        clock = FakeClock(1_700_000_000_000_000, step_us=1)
        writer = MarketJournalWriter(config, "kalshi", clock=clock, max_messages=1)
        boundaries = [writer.path.stat().st_size]
        for channel, payload, direction in items:
            writer.append(channel, payload, direction=direction)
            boundaries.append(writer.path.stat().st_size)
        writer.close()

        full_bytes = writer.path.read_bytes()
        full_records, full_size = read_market_journal(writer.path)
        assert full_size == len(full_bytes)

        cut = data.draw(st.integers(min_value=0, max_value=len(full_bytes)))
        cut_path = root / "cut.journal.zst"
        cut_path.write_bytes(full_bytes[:cut])

        got, good_size = read_market_journal(cut_path)
        expected_count = sum(1 for end in boundaries if end <= cut)
        assert len(got) == expected_count
        assert got == full_records[:expected_count]
        assert good_size == (boundaries[expected_count - 1] if expected_count > 0 else 0)


def test_close_is_idempotent_flushes_and_append_after_close_raises(tmp_path: Path) -> None:
    clock = FakeClock()
    config = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=256)

    r1 = writer.append("market", b"pending-before-close")
    assert writer.pending == 1

    writer.close()
    assert writer.pending == 0
    size_after_close = writer.path.stat().st_size

    writer.close()
    assert writer.pending == 0
    assert writer.path.stat().st_size == size_after_close

    records, good_size = read_market_journal(writer.path)
    assert good_size == size_after_close
    assert records[1:] == [r1]

    with pytest.raises(ValueError):
        writer.append("market", b"after-close")


def test_separate_connection_ids_on_same_source_and_day_are_isolated(tmp_path: Path) -> None:
    clock = FakeClock(1_700_000_000_000_000, step_us=1)
    config = LakeConfig(home=tmp_path)
    w1 = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=1)
    w2 = MarketJournalWriter(config, "polymarket", clock=clock, max_messages=1)

    assert w1.connection_id != w2.connection_id
    assert w1.path != w2.path
    assert w1.path.parent == w2.path.parent

    w1.append("market", b"w1-a")
    w1.append("market", b"w1-b")
    w1.close()

    r2a = w2.append("market", b"w2-a")
    r2b = w2.append("market", b"w2-b")
    w2.close()
    w2_bytes_before = w2.path.read_bytes()

    w1.path.write_bytes(w1.path.read_bytes()[:-5])

    records2, good2 = read_market_journal(w2.path)
    assert records2[1:] == [r2a, r2b]
    assert good2 == len(w2_bytes_before)

    reopened1 = MarketJournalWriter(
        config,
        "polymarket",
        clock=clock,
        connection_id=w1.connection_id,
        max_messages=1,
    )
    reopened1.close()
    assert w2.path.read_bytes() == w2_bytes_before


def test_a_failed_write_keeps_the_records_and_cuts_the_half_written_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk error mid-write must not leave a torn frame in front of later frames (review finding)."""
    lake = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(lake, "kalshi", clock=FakeClock(step_us=1), max_messages=100)
    writer.append("ticker", b"one")
    writer.append("ticker", b"two")
    size_before = writer.path.stat().st_size

    real_open = Path.open

    class Failing:
        def __init__(self, handle: object) -> None:
            self.handle = handle

        def __enter__(self) -> "Failing":
            self.handle.__enter__()  # type: ignore[attr-defined]
            return self

        def __exit__(self, *args: object) -> None:
            self.handle.__exit__(*args)  # type: ignore[attr-defined]

        def write(self, data: bytes) -> int:
            self.handle.write(data[: len(data) // 2])  # type: ignore[attr-defined]
            self.handle.flush()  # type: ignore[attr-defined]
            raise OSError("disk full")

        def __getattr__(self, name: str) -> object:
            return getattr(self.handle, name)

    def failing_open(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        handle = real_open(self, mode, *args, **kwargs)  # type: ignore[arg-type]
        return Failing(handle) if self == writer.path and mode == "ab" else handle

    monkeypatch.setattr(Path, "open", failing_open)
    with pytest.raises(OSError, match="disk full"):
        writer.flush()
    monkeypatch.setattr(Path, "open", real_open)

    assert writer.pending == 2 and writer.path.stat().st_size == size_before
    writer.append("ticker", b"three")
    writer.close()
    records, good = read_market_journal(writer.path)
    assert [r.payload for r in records if r.kind == "message"] == [b"one", b"two", b"three"]
    assert [r.conn_seq for r in records] == [0, 1, 2, 3]
    assert good == writer.path.stat().st_size


def test_a_failed_fsync_does_not_write_the_same_records_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(lake, "kalshi", clock=FakeClock(step_us=1), max_messages=100)
    writer.append("ticker", b"one")
    calls = {"n": 0}
    real_fsync = os.fsync

    def flaky_fsync(fd: int) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("fsync failed")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", flaky_fsync)
    with pytest.raises(OSError, match="fsync failed"):
        writer.flush()
    writer.append("ticker", b"two")
    writer.close()
    records, _ = read_market_journal(writer.path)
    assert [r.conn_seq for r in records] == [0, 1, 2]


def test_an_append_flushes_a_record_that_has_waited_longer_than_max_age(tmp_path: Path) -> None:
    clock = FakeClock()
    writer = MarketJournalWriter(
        LakeConfig(home=tmp_path), "kalshi", clock=clock, max_messages=100, max_age_us=100_000
    )
    writer.append("ticker", b"old")
    clock.advance(100_000)
    writer.append("ticker", b"new")
    assert writer.pending == 0
    assert [r.payload for r in read_market_journal(writer.path)[0]][-2:] == [b"old", b"new"]


def test_auto_flush_false_never_touches_the_disk_on_append(tmp_path: Path) -> None:
    writer = MarketJournalWriter(
        LakeConfig(home=tmp_path),
        "kalshi",
        clock=FakeClock(step_us=1),
        max_messages=2,
        auto_flush=False,
    )
    for i in range(5):
        writer.append("ticker", str(i).encode())
    assert writer.pending == 5 and len(read_market_journal(writer.path)[0]) == 1  # the header only
    writer.flush()
    assert writer.pending == 0 and len(read_market_journal(writer.path)[0]) == 6
