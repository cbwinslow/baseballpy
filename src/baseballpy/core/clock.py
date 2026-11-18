"""Process-wide arrival clock (UTC microseconds) and start-up SNTP offset check (ADR 147).

Every incoming live market message and MLB poll answer takes its arrival stamp from one
:class:`ArrivalClock`. An anchor ``(anchor_wall_us, anchor_mono_ns)`` is captured once at
construction and all subsequent stamps advance monotonically from ``mono_ns``, so system
wall-clock adjustments during a run never make stamps jump or go backwards.

Before recording starts, :func:`check_clock` queries SNTP servers over UDP port 123 (stdlib
``socket``, no new dependency) to measure and audit-log the machine's offset from network time.
Measured offsets are reported in :class:`ClockCheck` and never applied to arrival stamps, so
replaying a recorded journal always produces identical timestamps.
"""

import math
import os
import socket
import statistics
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from baseballpy.core.audit import STATUS_FAILURE, STATUS_SUCCESS, AuditEvent
from baseballpy.core.config import ClockConfig

#: Standard NTP/SNTP UDP port.
SNTP_PORT = 123
#: Fixed length in bytes of a standard SNTPv3/v4 packet.
SNTP_PACKET_SIZE = 48
#: SNTP client header (40 bytes): LI=0, VN=3, Mode=3 (0x1B), followed by 39 zero bytes.
_SNTP_REQUEST_HEADER = b"\x1b" + b"\x00" * 39
#: Seconds between the NTP epoch (1900-01-01) and the Unix epoch (1970-01-01).
_NTP_EPOCH_DELTA = 2_208_988_800
#: Scale factor converting a 32-bit NTP fractional second to seconds.
_NTP_FRAC_SCALE = float(1 << 32)
#: Allowed SNTP reply mode: 4 (server); unicast clients discard broadcast mode 5.
_VALID_SERVER_MODES = (4,)
#: Leap indicator 3 signals an unsynchronized / alarm server clock.
_LI_UNSYNCHRONIZED = 3
#: Highest valid SNTP stratum (0 is kiss-of-death/unspecified; 16+ is unsynchronized).
_MAX_VALID_STRATUM = 15


class ClockSource(Protocol):
    """Raw wall and monotonic clock readings (injectable so tests use a fake clock)."""

    def wall_us(self) -> int:
        """Current UTC wall time in microseconds since the Unix epoch."""
        ...

    def mono_ns(self) -> int:
        """Current monotonic clock reading in nanoseconds."""
        ...


class WallClock(Protocol):
    """Object that reports current UTC wall time in microseconds."""

    def wall_us(self) -> int:
        """Current UTC wall time in microseconds since the Unix epoch."""
        ...


class SystemClockSource:
    """Real system clock backed by ``time.time_ns`` and ``time.perf_counter_ns``."""

    def wall_us(self) -> int:
        """Current UTC wall time in microseconds since the Unix epoch."""
        return time.time_ns() // 1000

    def mono_ns(self) -> int:
        """Current monotonic clock reading in nanoseconds."""
        return time.perf_counter_ns()


class ArrivalClock:
    """Monotonic, non-decreasing UTC microsecond arrival clock anchored once at construction."""

    def __init__(self, source: ClockSource | None = None) -> None:
        self._source: ClockSource = SystemClockSource() if source is None else source
        self._anchor_wall_us = self._source.wall_us()
        self._anchor_mono_ns = self._source.mono_ns()
        self._last_us = self._anchor_wall_us
        self._lock = threading.Lock()

    def wall_us(self) -> int:
        """Current arrival-clock UTC time in microseconds (delegates to :meth:`now_us`)."""
        return self.now_us()

    def now_us(self) -> int:
        """Return the arrival timestamp in UTC microseconds, strictly non-decreasing."""
        elapsed_us = (self._source.mono_ns() - self._anchor_mono_ns) // 1000
        candidate = self._anchor_wall_us + elapsed_us
        with self._lock:
            if candidate > self._last_us:
                self._last_us = candidate
            return self._last_us


_clock_lock = threading.Lock()
_shared_clock: ArrivalClock | None = None


def get_clock() -> ArrivalClock:
    """Return the process-wide :class:`ArrivalClock`, created lazily under a lock."""
    global _shared_clock
    with _clock_lock:
        if _shared_clock is None:
            _shared_clock = ArrivalClock()
        return _shared_clock


def us_to_iso(us: int) -> str:
    """UTC microseconds since the Unix epoch as an ISO 8601 text with microseconds (exact, no float)."""
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=us)).isoformat()


def _ntp_to_unix_s(sec: int, frac: int) -> float:
    """Convert a 64-bit NTP timestamp ``(seconds_since_1900, frac)`` to Unix epoch seconds."""
    return (sec - _NTP_EPOCH_DELTA) + (frac / _NTP_FRAC_SCALE)


def parse_sntp_reply(
    packet: bytes,
    t1_us: int,
    t4_us: int,
    expected_origin: bytes | None = None,
) -> tuple[float, float]:
    """Parse a 48-byte SNTP reply and return ``(offset_ms, rtt_ms)``.

    ``t1_us`` is our request send time and ``t4_us`` is our reply receive time in UTC
    microseconds. When ``expected_origin`` is provided, ``packet[24:32]`` must match it.
    Raises :class:`ValueError` if ``packet`` is not 48 bytes, fails origin validation,
    carries leap indicator 3, has mode != 4 or stratum outside 1..15, has a zero receive or
    transmit timestamp, or yields non-finite values or a negative round-trip time.
    """
    if len(packet) != SNTP_PACKET_SIZE:
        raise ValueError(f"expected {SNTP_PACKET_SIZE}-byte SNTP packet, got {len(packet)}")
    if expected_origin is not None and packet[24:32] != expected_origin:
        raise ValueError("SNTP reply originate timestamp does not match request nonce")
    leap = packet[0] >> 6
    if leap == _LI_UNSYNCHRONIZED:
        raise ValueError("SNTP reply has leap indicator 3 (unsynchronized)")
    mode = packet[0] & 0x07
    if mode not in _VALID_SERVER_MODES:
        raise ValueError(f"unexpected SNTP mode {mode} (expected 4)")
    stratum = packet[1]
    if stratum == 0 or stratum > _MAX_VALID_STRATUM:
        raise ValueError(f"invalid SNTP stratum {stratum}")
    rx_sec, rx_frac = _unpack_ts(packet, 32)
    if rx_sec == 0 and rx_frac == 0:
        raise ValueError("SNTP reply has zero receive timestamp")
    tx_sec, tx_frac = _unpack_ts(packet, 40)
    if tx_sec == 0 and tx_frac == 0:
        raise ValueError("SNTP reply has zero transmit timestamp (kiss-of-death / stratum 0)")

    t1 = t1_us / 1_000_000.0
    t2 = _ntp_to_unix_s(rx_sec, rx_frac)
    t3 = _ntp_to_unix_s(tx_sec, tx_frac)
    t4 = t4_us / 1_000_000.0
    offset_ms = (((t2 - t1) + (t3 - t4)) / 2.0) * 1000.0
    rtt_ms = ((t4 - t1) - (t3 - t2)) * 1000.0
    if not (math.isfinite(offset_ms) and math.isfinite(rtt_ms)):
        raise ValueError("SNTP timestamps produced non-finite offset or round-trip time")
    if rtt_ms < 0:
        raise ValueError(f"SNTP reply produced negative round-trip time ({rtt_ms:.3f} ms)")
    return offset_ms, rtt_ms


def _unpack_ts(packet: bytes, offset: int) -> tuple[int, int]:
    """Unpack an unsigned big-endian 64-bit NTP timestamp ``(seconds, fraction)``."""
    sec = int.from_bytes(packet[offset : offset + 4], "big")
    frac = int.from_bytes(packet[offset + 4 : offset + 8], "big")
    return sec, frac


class SntpQuery(Protocol):
    """Callable that queries one SNTP server and returns ``(offset_ms, rtt_ms)``."""

    def __call__(self, server: str, *, timeout_s: float, clock: WallClock) -> tuple[float, float]:
        """Query ``server`` with ``timeout_s`` using ``clock.wall_us()``."""
        ...


def query_sntp(
    server: str,
    *,
    timeout_s: float = 2.0,
    clock: WallClock | None = None,
) -> tuple[float, float]:
    """Exchange one 48-byte SNTP packet with ``server`` over UDP port 123."""
    src: WallClock = get_clock() if clock is None else clock
    infos = socket.getaddrinfo(server, SNTP_PORT, type=socket.SOCK_DGRAM)
    last_err: OSError | ValueError | None = None
    for family, socktype, proto, _, sockaddr in infos:
        nonce = os.urandom(8)
        request = _SNTP_REQUEST_HEADER + nonce
        try:
            with socket.socket(family, socktype, proto) as sock:
                sock.settimeout(timeout_s)
                sock.connect(sockaddr)
                t1_us = src.wall_us()
                t1_mono_ns = time.perf_counter_ns()
                sock.send(request)
                packet = sock.recv(1024)
                t4_us = t1_us + (time.perf_counter_ns() - t1_mono_ns) // 1000
            return parse_sntp_reply(packet, t1_us, t4_us, expected_origin=nonce)
        except (OSError, ValueError) as exc:
            last_err = exc
            continue
    if last_err is not None:
        raise last_err
    raise OSError(f"no UDP address resolved for {server!r}")


@dataclass(frozen=True)
class ClockCheck:
    """Result of querying configured SNTP servers against the local clock."""

    offset_ms: float | None
    rtt_ms: float | None
    server: str | None
    verdict: str
    failures: tuple[str, ...]

    def should_refuse(self, require: bool) -> bool:
        """True only when ``require`` is true and ``verdict`` is ``"refuse"``.

        An ``"unreachable"`` network time server is treated as a warning, not a refusal, so
        recording can proceed when offline or when outbound UDP/123 is blocked.
        """
        return require and self.verdict == "refuse"

    def to_audit_event(self) -> AuditEvent:
        """Build the ``clock_check`` :class:`~baseballpy.core.audit.AuditEvent`."""
        offset = "na" if self.offset_ms is None else f"{self.offset_ms:.3f}"
        rtt = "na" if self.rtt_ms is None else f"{self.rtt_ms:.3f}"
        return AuditEvent(
            timestamp_utc=datetime.now(UTC).isoformat(),
            operation="clock_check",
            source="clock",
            status=STATUS_FAILURE if self.verdict == "refuse" else STATUS_SUCCESS,
            endpoint=self.server or "",
            destination=f"offset_ms={offset};rtt_ms={rtt};verdict={self.verdict}",
            error="; ".join(self.failures) if self.failures else None,
        )


def check_clock(
    config: ClockConfig,
    *,
    clock: WallClock | None = None,
    query: SntpQuery = query_sntp,
) -> ClockCheck:
    """Query every server in ``config.servers`` and classify the clock offset.

    Servers that time out or raise :class:`OSError` or :class:`ValueError` are ignored and
    recorded in ``failures``. Uses the median offset of responding servers, selects the
    respondent with the smallest round-trip time as ``server`` (and its ``rtt_ms``), and
    returns verdict ``"unreachable"`` without raising if no server answered.
    """
    src: WallClock = get_clock() if clock is None else clock
    samples: list[tuple[str, float, float]] = []
    failures: list[str] = []
    for server in config.servers:
        try:
            offset_ms, rtt_ms = query(server, timeout_s=config.timeout_s, clock=src)
        except (OSError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            failures.append(f"{server}: {detail}")
            continue
        samples.append((server, offset_ms, rtt_ms))

    if not samples:
        return ClockCheck(
            offset_ms=None,
            rtt_ms=None,
            server=None,
            verdict="unreachable",
            failures=tuple(failures),
        )

    best_server, _, best_rtt = min(samples, key=lambda item: item[2])
    median_offset = float(statistics.median(item[1] for item in samples))
    abs_offset = abs(median_offset)
    if abs_offset <= config.warn_ms:
        verdict = "ok"
    elif abs_offset <= config.refuse_ms:
        verdict = "warn"
    else:
        verdict = "refuse"
    return ClockCheck(
        offset_ms=median_offset,
        rtt_ms=best_rtt,
        server=best_server,
        verdict=verdict,
        failures=tuple(failures),
    )


def drift_changed(previous: ClockCheck, latest: ClockCheck, limit_ms: float) -> bool:
    """True only when both checks have an offset and ``abs(latest - previous) > limit_ms``."""
    if previous.offset_ms is None or latest.offset_ms is None:
        return False
    return abs(latest.offset_ms - previous.offset_ms) > limit_ms


__all__ = [
    "ArrivalClock",
    "ClockCheck",
    "ClockSource",
    "SNTP_PACKET_SIZE",
    "SNTP_PORT",
    "SntpQuery",
    "SystemClockSource",
    "WallClock",
    "check_clock",
    "drift_changed",
    "get_clock",
    "parse_sntp_reply",
    "query_sntp",
    "us_to_iso",
]
