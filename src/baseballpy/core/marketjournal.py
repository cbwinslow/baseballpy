"""Append-only binary journal for market websocket frames (OpenSpec ``market-recorder``, ADR 145).

One file per websocket connection lives at
``raw/<source>/_market_ws/<UTC date>/<connection_id>.journal.zst`` (the leading underscore hides the
folder from readers, the raw converter and the layout audit). Each record reuses the frame container
of :mod:`baseballpy.core.responselog` (``>III`` header of compressed size, unpacked size and crc32
of compressed bytes, followed by one zstd frame).

Unlike :class:`~baseballpy.sources.mlb_api.live.journal.LiveJournal`, messages are buffered in memory
and written in group-commit batches (``max_messages`` or ``max_age_us``) with one ``write`` and
``os.fsync`` per flush, while arrival timestamps are captured at the start of
:meth:`MarketJournalWriter.append` before framing, locking or flushing.
"""

import json
import logging
import os
import secrets
import struct
import threading
import zlib
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, Self

import pyarrow as pa

from baseballpy.core.clock import get_clock
from baseballpy.core.config import MARKET_WS_DIRNAME, LakeConfig
from baseballpy.core.responselog import _HEADER as FRAME_HEADER
from baseballpy.core.responselog import _codec as journal_codec

logger = logging.getLogger(__name__)

#: Default group-commit message count threshold.
DEFAULT_MAX_MESSAGES = 256
#: Default group-commit age threshold in microseconds (100 ms).
DEFAULT_MAX_AGE_US = 100_000
#: pending bytes that force a flush (a burst of large book snapshots must not pile up in memory)
MAX_PENDING_BYTES = 4 * 1024 * 1024
#: a frame that claims to unpack to more than this is damaged (the size field is not covered by the crc)
MAX_FRAME_BYTES = 1 << 30

_KIND_HEADER = "header"
_KIND_MESSAGE = "message"
_KIND_GAP = "gap"
_DIR_RECV = "recv"
_DIR_SEND = "send"

_KIND_TO_BYTE: dict[str, int] = {
    _KIND_HEADER: 0,
    _KIND_MESSAGE: 1,
    _KIND_GAP: 2,
}
_BYTE_TO_KIND: dict[int, str] = {code: name for name, code in _KIND_TO_BYTE.items()}

_DIR_TO_BYTE: dict[str, int] = {
    _DIR_RECV: 0,
    _DIR_SEND: 1,
}
_BYTE_TO_DIR: dict[int, str] = {code: name for name, code in _DIR_TO_BYTE.items()}

_RECORD_PREFIX = struct.Struct(">BQQB")
_U32 = struct.Struct(">I")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class ClockLike(Protocol):
    """Microsecond UTC clock protocol (satisfied by :class:`~baseballpy.core.clock.ArrivalClock`)."""

    def now_us(self) -> int:
        """Return the current timestamp in UTC microseconds."""
        ...


@dataclass(frozen=True, slots=True)
class MarketRecord:
    """One decoded record from a market websocket journal."""

    kind: str
    arrival_us: int
    conn_seq: int
    direction: str
    channel: str
    payload: bytes


def _utc_date(us: int) -> str:
    """Return the ISO ``YYYY-MM-DD`` UTC date for microsecond timestamp ``us``."""
    return (_EPOCH + timedelta(microseconds=us)).date().isoformat()


def _find_existing_journal(config: LakeConfig, source: str, connection_id: str) -> Path | None:
    """Find an existing journal file for ``connection_id`` across all date folders of ``source``."""
    ws_root = config.raw_root / source / MARKET_WS_DIRNAME
    if not ws_root.is_dir():
        return None
    filename = f"{connection_id}.journal.zst"
    for date_dir in sorted(ws_root.iterdir()):
        if not date_dir.is_dir():
            continue
        candidate = date_dir / filename
        if candidate.is_file():
            return candidate
    return None


def _pack_record(record: MarketRecord) -> bytes:
    """Serialize one :class:`MarketRecord` into its uncompressed binary body."""
    kind_code = _KIND_TO_BYTE.get(record.kind)
    if kind_code is None:
        raise ValueError(f"unknown market journal record kind {record.kind!r}")
    dir_code = _DIR_TO_BYTE.get(record.direction)
    if dir_code is None:
        raise ValueError(f"unknown market journal direction {record.direction!r}")
    if record.arrival_us < 0:
        raise ValueError(f"arrival_us must be non-negative, got {record.arrival_us}")
    if record.conn_seq < 0:
        raise ValueError(f"conn_seq must be non-negative, got {record.conn_seq}")
    channel_bytes = record.channel.encode("utf-8")
    return b"".join(
        (
            _RECORD_PREFIX.pack(kind_code, record.arrival_us, record.conn_seq, dir_code),
            _U32.pack(len(channel_bytes)),
            channel_bytes,
            _U32.pack(len(record.payload)),
            record.payload,
        )
    )


def _unpack_record(data: bytes) -> MarketRecord:
    """Deserialize one uncompressed binary body into a :class:`MarketRecord`."""
    if len(data) < _RECORD_PREFIX.size:
        raise ValueError("market journal record is shorter than fixed prefix")
    raw_kind, raw_arrival_us, raw_conn_seq, raw_dir = _RECORD_PREFIX.unpack_from(data, 0)
    kind = _BYTE_TO_KIND.get(int(raw_kind))
    if kind is None:
        raise ValueError(f"unknown market journal kind byte {raw_kind!r}")
    direction = _BYTE_TO_DIR.get(int(raw_dir))
    if direction is None:
        raise ValueError(f"unknown market journal direction byte {raw_dir!r}")

    pos = _RECORD_PREFIX.size
    if pos + _U32.size > len(data):
        raise ValueError("market journal record truncated before channel length")
    channel_len = int(_U32.unpack_from(data, pos)[0])
    pos += _U32.size
    if pos + channel_len > len(data):
        raise ValueError("market journal record truncated inside channel")
    channel = data[pos : pos + channel_len].decode("utf-8")
    pos += channel_len

    if pos + _U32.size > len(data):
        raise ValueError("market journal record truncated before payload length")
    payload_len = int(_U32.unpack_from(data, pos)[0])
    pos += _U32.size
    if pos + payload_len > len(data):
        raise ValueError("market journal record truncated inside payload")
    payload = data[pos : pos + payload_len]
    pos += payload_len

    if pos != len(data):
        raise ValueError("market journal record has trailing bytes")
    return MarketRecord(
        kind=kind,
        arrival_us=int(raw_arrival_us),
        conn_seq=int(raw_conn_seq),
        direction=direction,
        channel=channel,
        payload=payload,
    )


def _encode_frame(record: MarketRecord) -> bytes:
    """Pack and compress one :class:`MarketRecord` into a framed journal record."""
    packed = _pack_record(record)
    compressed: bytes = journal_codec().compress(packed, asbytes=True)
    return FRAME_HEADER.pack(len(compressed), len(packed), zlib.crc32(compressed)) + compressed


def _truncate_file(path: Path, size: int) -> None:
    """Truncate an existing journal file to ``size`` bytes and fsync it."""
    with path.open("r+b") as handle:
        handle.truncate(size)
        handle.flush()
        os.fsync(handle.fileno())


def new_connection_id(
    config: LakeConfig,
    source: str,
    clock: ClockLike | None = None,
) -> str:
    """Return a unique ``<16-digit-us>-<6-hex>`` connection id unused under ``_market_ws``."""
    active_clock: ClockLike = get_clock() if clock is None else clock
    while True:
        candidate = f"{active_clock.now_us():016d}-{secrets.token_hex(3)}"
        if _find_existing_journal(config, source, candidate) is None:
            return candidate


def read_market_journal(path: Path) -> tuple[list[MarketRecord], int]:
    """Read whole records from ``path`` and return ``(records, good_bytes)``.

    Reading stops at the first truncated frame, crc32 mismatch, zstd decode failure, or record body
    unpack failure without raising.
    """
    records: list[MarketRecord] = []
    if not path.is_file():
        return records, 0
    data = path.read_bytes()
    codec = journal_codec()
    at = 0
    while at + FRAME_HEADER.size <= len(data):
        compressed_size, packed_size, crc = FRAME_HEADER.unpack_from(data, at)
        start = at + FRAME_HEADER.size
        end = start + int(compressed_size)
        if (
            end > len(data)
            or int(packed_size) > MAX_FRAME_BYTES
            or zlib.crc32(data[start:end]) != crc
        ):
            break
        try:
            packed: bytes = codec.decompress(
                data[start:end], decompressed_size=int(packed_size), asbytes=True
            )
            if len(packed) != int(packed_size):
                raise ValueError("decompressed payload size does not match frame header")
            record = _unpack_record(packed)
        except (ValueError, struct.error, pa.ArrowException):
            break
        records.append(record)
        at = end
    return records, at


class MarketJournalWriter:
    """Thread-safe, group-committed writer for one websocket connection's raw journal."""

    def __init__(
        self,
        config: LakeConfig,
        source: str,
        *,
        clock: ClockLike | None = None,
        connection_id: str | None = None,
        max_messages: int = DEFAULT_MAX_MESSAGES,
        max_age_us: int = DEFAULT_MAX_AGE_US,
        auto_flush: bool = True,
        header: Mapping[str, Any] | None = None,
    ) -> None:
        if max_messages <= 0:
            raise ValueError(f"max_messages must be positive, got {max_messages}")
        if max_age_us <= 0:
            raise ValueError(f"max_age_us must be positive, got {max_age_us}")

        self._config = config
        self.source = source
        self._clock: ClockLike = get_clock() if clock is None else clock
        self._max_messages = max_messages
        self._max_age_us = max_age_us
        self._lock = threading.Lock()  # the queue: sequence, stamps, pending frames
        self._io_lock = threading.Lock()  # the disk: one flush at a time, in order
        self._pending: list[tuple[int, bytes]] = []
        self._pending_bytes = 0
        self._auto_flush = auto_flush
        self._closed = False

        if connection_id is None:
            self.connection_id = new_connection_id(config, source, self._clock)
            existing_path: Path | None = None
        else:
            self.connection_id = connection_id
            existing_path = _find_existing_journal(config, source, connection_id)

        self._next_seq = 0
        if existing_path is not None:
            self.path = existing_path
            self._open_existing(existing_path, header)
        else:
            started_us = self._clock.now_us()
            self.path = config.market_journal_path(
                source, _utc_date(started_us), self.connection_id
            )
            self._write_header(started_us, header)

    def _open_existing(self, existing_path: Path, header: Mapping[str, Any] | None) -> None:
        """Repair any torn tail on ``existing_path`` or rewrite a torn header."""
        records, good = read_market_journal(existing_path)
        file_size = existing_path.stat().st_size
        if records and records[0].kind == _KIND_HEADER:
            if file_size != good:
                logger.warning(
                    "market journal %s: torn record cut (%d bytes kept, %d dropped)",
                    existing_path,
                    good,
                    file_size - good,
                )
                _truncate_file(existing_path, good)
            self._next_seq = 1 + max(r.conn_seq for r in records)
            return

        logger.warning(
            "market journal %s: torn header truncated (%d bytes kept, %d dropped)",
            existing_path,
            0,
            file_size,
        )
        _truncate_file(existing_path, 0)
        self._write_header(self._clock.now_us(), header)

    def _write_header(self, started_us: int, header: Mapping[str, Any] | None) -> None:
        """Encode and fsync the initial ``conn_seq=0`` header record."""
        meta: dict[str, Any] = dict(header) if header is not None else {}
        meta["connection_id"] = self.connection_id
        meta["source"] = self.source
        meta["started_us"] = started_us
        payload = json.dumps(meta, sort_keys=True, separators=(",", ":")).encode("utf-8")
        record = MarketRecord(
            kind=_KIND_HEADER,
            arrival_us=started_us,
            conn_seq=0,
            direction=_DIR_RECV,
            channel="",
            payload=payload,
        )
        frame = _encode_frame(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab" if self.path.exists() else "xb") as handle:
            handle.write(frame)
            handle.flush()
            os.fsync(handle.fileno())
        self._next_seq = 1

    @property
    def pending(self) -> int:
        """Number of framed records currently waiting in memory to be flushed."""
        with self._lock:
            return len(self._pending)

    def append(
        self,
        channel: str,
        payload: bytes,
        *,
        direction: str = _DIR_RECV,
        kind: str = _KIND_MESSAGE,
    ) -> MarketRecord:
        """Stamp, frame and queue one record.

        The stamp and the sequence number are taken under one lock, so they rise together even with several
        callers. The record is flushed at once when ``max_messages`` or ``MAX_PENDING_BYTES`` is reached, or when
        the oldest pending record is ``max_age_us`` old; a quiet socket is flushed by :meth:`flush_if_due`,
        which the recorder calls on a short timer. With ``auto_flush=False`` an append never touches the disk (an
        asyncio caller flushes from a worker thread with :meth:`flush`).
        """
        if kind not in _KIND_TO_BYTE:
            raise ValueError(f"unknown market journal record kind {kind!r}")
        if direction not in _DIR_TO_BYTE:
            raise ValueError(f"unknown market journal direction {direction!r}")
        with self._lock:
            if self._closed:
                raise ValueError("cannot append to a closed MarketJournalWriter")
            arrival_us = self._clock.now_us()
            conn_seq = self._next_seq
            record = MarketRecord(
                kind=kind,
                arrival_us=arrival_us,
                conn_seq=conn_seq,
                direction=direction,
                channel=channel,
                payload=payload,
            )
            frame = _encode_frame(record)
            self._next_seq = conn_seq + 1
            self._pending.append((arrival_us, frame))
            self._pending_bytes += len(frame)
            due = (
                len(self._pending) >= self._max_messages
                or self._pending_bytes >= MAX_PENDING_BYTES
                or arrival_us - self._pending[0][0] >= self._max_age_us
            )
        if due and self._auto_flush:
            self._flush()
        return record

    def _flush(self) -> None:
        """Write the pending frames in one ``write`` and ``fsync``; the queue lock is free while the disk works.

        If the write fails, the frames go back to the front of the queue and the file is cut back to its size
        before the write, so a half-written frame is never followed by later frames. If only ``fsync`` fails the
        bytes are already in the file, so they are not queued again (that would repeat sequence numbers).
        """
        with self._io_lock:
            with self._lock:
                batch = self._pending
                self._pending = []
                self._pending_bytes = 0
            if not batch:
                return
            data = b"".join(frame for _, frame in batch)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab") as handle:
                start = os.fstat(handle.fileno()).st_size
                try:
                    handle.write(data)
                    handle.flush()
                except OSError:
                    with self._lock:
                        self._pending = batch + self._pending
                        self._pending_bytes += len(data)
                    with suppress(OSError):
                        handle.truncate(start)
                    raise
                os.fsync(handle.fileno())

    def flush(self) -> None:
        """Flush all pending records to disk; no-op when empty or closed."""
        with self._lock:
            if self._closed or not self._pending:
                return
        self._flush()

    def flush_if_due(self) -> bool:
        """Flush pending records if the oldest has aged at least ``max_age_us``."""
        with self._lock:
            if self._closed or not self._pending:
                return False
            if self._clock.now_us() - self._pending[0][0] < self._max_age_us:
                return False
        self._flush()
        return True

    def close(self) -> None:
        """Flush any pending records and mark this writer closed (idempotent)."""
        with self._lock:
            if self._closed:
                return
        try:
            self._flush()
        finally:
            with self._lock:
                self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


__all__ = [
    "ClockLike",
    "DEFAULT_MAX_AGE_US",
    "DEFAULT_MAX_MESSAGES",
    "MarketJournalWriter",
    "MAX_PENDING_BYTES",
    "MarketRecord",
    "new_connection_id",
    "read_market_journal",
]
