"""Tests for the process-wide arrival clock and start-up SNTP check (market-recorder 1.1-1.2)."""

import math
import os
import socket
import struct
import threading
import time
from datetime import datetime
from pathlib import Path

import pydantic
import pytest
from hypothesis import given
from hypothesis import strategies as st

import baseballpy.core.clock as clock_mod
from baseballpy.core.audit import STATUS_FAILURE, STATUS_SUCCESS, AuditLogger
from baseballpy.core.clock import (
    ArrivalClock,
    ClockCheck,
    check_clock,
    drift_changed,
    get_clock,
    parse_sntp_reply,
    query_sntp,
    us_to_iso,
)
from baseballpy.core.config import AuditConfig, ClockConfig

_NTP_EPOCH_DELTA = 2_208_988_800


class FakeClockSource:
    def __init__(self, wall_us: int, mono_ns: int = 0) -> None:
        self.wall = wall_us
        self.mono = mono_ns

    def wall_us(self) -> int:
        return self.wall

    def mono_ns(self) -> int:
        return self.mono


def _us_to_ntp(t_us: int) -> tuple[int, int]:
    unix_sec, rem_us = divmod(t_us, 1_000_000)
    ntp_sec = unix_sec + _NTP_EPOCH_DELTA
    ntp_frac = round(rem_us * (1 << 32) / 1_000_000)
    if ntp_frac >= (1 << 32):
        ntp_sec += 1
        ntp_frac -= 1 << 32
    return ntp_sec, ntp_frac


def _pack_sntp_reply(
    t2_us: int,
    t3_us: int,
    *,
    leap: int = 0,
    mode: int = 4,
    stratum: int = 2,
    zero_rx: bool = False,
    zero_tx: bool = False,
    origin: bytes | None = None,
) -> bytes:
    buf = bytearray(48)
    buf[0] = ((leap & 0x03) << 6) | (3 << 3) | (mode & 0x07)
    buf[1] = stratum & 0xFF
    if origin is not None:
        buf[24:32] = origin
    if not zero_rx:
        sec2, frac2 = _us_to_ntp(t2_us)
        struct.pack_into("!II", buf, 32, sec2, frac2)
    if not zero_tx:
        sec3, frac3 = _us_to_ntp(t3_us)
        struct.pack_into("!II", buf, 40, sec3, frac3)
    return bytes(buf)


def test_now_us_ignores_wall_clock_jumps_and_follows_monotonic_source() -> None:
    source = FakeClockSource(wall_us=1_700_000_000_000_000, mono_ns=10_000_000)
    clock = ArrivalClock(source)
    t0 = clock.now_us()
    assert t0 == 1_700_000_000_000_000

    source.wall -= 60_000_000
    source.mono += 5_000_000
    assert clock.now_us() == t0 + 5_000
    assert clock.wall_us() == t0 + 5_000

    source.wall += 120_000_000
    source.mono += 2_000_000
    assert clock.now_us() == t0 + 7_000
    assert clock.wall_us() == t0 + 7_000


def test_now_us_is_non_decreasing_and_has_microsecond_resolution() -> None:
    source = FakeClockSource(wall_us=1_700_000_000_000_000, mono_ns=1_000)
    clock = ArrivalClock(source)
    t0 = clock.now_us()

    assert clock.now_us() == t0

    source.mono += 500
    assert clock.now_us() == t0

    source.mono += 1_000  # 1500 ns total advance -> +1 us
    t1 = clock.now_us()
    assert t1 == t0 + 1

    source.mono -= 5_000
    assert clock.now_us() == t1


def test_parse_sntp_reply_returns_known_offset_and_rtt() -> None:
    t1_us = 1_700_000_000_000_000
    t2_us = t1_us + 50_000  # server +40 ms ahead, 10 ms outbound delay
    t3_us = t1_us + 52_000  # 2 ms server processing time
    t4_us = t1_us + 22_000  # 10 ms return delay -> rtt = 20 ms
    nonce = b"\x10\x20\x30\x40\x50\x60\x70\x80"
    packet = _pack_sntp_reply(t2_us, t3_us, mode=4, origin=nonce)

    offset_ms, rtt_ms = parse_sntp_reply(packet, t1_us, t4_us, expected_origin=nonce)
    assert offset_ms == pytest.approx(40.0, abs=1e-3)
    assert rtt_ms == pytest.approx(20.0, abs=1e-3)


def test_parse_sntp_reply_negative_offset() -> None:
    t1_us = 1_700_000_000_000_000
    t2_us = t1_us - 115_000
    t3_us = t1_us - 115_000
    t4_us = t1_us + 20_000
    packet = _pack_sntp_reply(t2_us, t3_us)

    offset_ms, rtt_ms = parse_sntp_reply(packet, t1_us, t4_us)
    assert offset_ms == pytest.approx(-125.0, abs=1e-3)
    assert rtt_ms == pytest.approx(20.0, abs=1e-3)


@pytest.mark.parametrize("length", [0, 1, 47, 49, 64])
def test_parse_sntp_reply_rejects_wrong_length(length: int) -> None:
    with pytest.raises(ValueError, match="48-byte"):
        parse_sntp_reply(b"\x24" * length, 1_700_000_000_000_000, 1_700_000_000_010_000)


def test_parse_sntp_reply_rejects_nonce_mismatch() -> None:
    t1_us = 1_700_000_000_000_000
    packet = _pack_sntp_reply(t1_us, t1_us, origin=b"\x01\x02\x03\x04\x05\x06\x07\x08")
    with pytest.raises(ValueError, match="nonce"):
        parse_sntp_reply(
            packet,
            t1_us,
            t1_us + 5_000,
            expected_origin=b"\x08\x07\x06\x05\x04\x03\x02\x01",
        )


def test_parse_sntp_reply_rejects_leap_indicator_3() -> None:
    t1_us = 1_700_000_000_000_000
    packet = _pack_sntp_reply(t1_us, t1_us, leap=3)
    with pytest.raises(ValueError, match="leap indicator 3"):
        parse_sntp_reply(packet, t1_us, t1_us + 5_000)


@pytest.mark.parametrize("mode", [0, 1, 2, 3, 5, 6, 7])
def test_parse_sntp_reply_rejects_bad_mode(mode: int) -> None:
    t1_us = 1_700_000_000_000_000
    packet = _pack_sntp_reply(t1_us, t1_us, mode=mode)
    with pytest.raises(ValueError, match="originate|mode"):
        parse_sntp_reply(packet, t1_us, t1_us + 5_000)


@pytest.mark.parametrize("stratum", [0, 16, 17, 255])
def test_parse_sntp_reply_rejects_invalid_stratum(stratum: int) -> None:
    t1_us = 1_700_000_000_000_000
    packet = _pack_sntp_reply(t1_us, t1_us, stratum=stratum)
    with pytest.raises(ValueError, match="stratum"):
        parse_sntp_reply(packet, t1_us, t1_us + 5_000)


def test_parse_sntp_reply_rejects_zero_receive_time() -> None:
    t1_us = 1_700_000_000_000_000
    packet = _pack_sntp_reply(t1_us, t1_us, zero_rx=True)
    with pytest.raises(ValueError, match="zero receive"):
        parse_sntp_reply(packet, t1_us, t1_us + 5_000)


def test_parse_sntp_reply_rejects_zero_transmit_time() -> None:
    t1_us = 1_700_000_000_000_000
    packet = _pack_sntp_reply(t1_us, t1_us, zero_tx=True)
    with pytest.raises(ValueError, match="zero transmit"):
        parse_sntp_reply(packet, t1_us, t1_us + 5_000)


def test_parse_sntp_reply_rejects_negative_rtt() -> None:
    t1_us = 1_700_000_000_000_000
    t2_us = t1_us + 50_000
    t3_us = t1_us + 80_000  # server delta = +30 ms
    t4_us = t1_us + 10_000  # local delta = +10 ms -> rtt = -20 ms
    packet = _pack_sntp_reply(t2_us, t3_us)
    with pytest.raises(ValueError, match="negative round-trip"):
        parse_sntp_reply(packet, t1_us, t4_us)


@given(packet=st.binary(min_size=48, max_size=48))
def test_parse_sntp_reply_arbitrary_48_bytes_returns_finite_or_value_error(packet: bytes) -> None:
    t1_us = 1_700_000_000_000_000
    t4_us = t1_us + 10_000
    try:
        offset_ms, rtt_ms = parse_sntp_reply(packet, t1_us, t4_us)
    except ValueError:
        return
    assert math.isfinite(offset_ms) and math.isfinite(rtt_ms)
    assert rtt_ms >= 0


def test_query_sntp_sends_nonce_connects_and_uses_monotonic_rtt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t1_us = 1_700_000_000_000_000
    fixed_nonce = b"\xaa\xbb\xcc\xdd\x11\x22\x33\x44"
    timeouts: list[float | None] = []
    connected: list[tuple[str, int]] = []
    sent: list[bytes] = []
    mono_state = {"ns": 1_000_000_000}

    class FakeSocket:
        def __init__(self, family: int, socktype: int, proto: int) -> None:
            self.last_sent = b""

        def __enter__(self) -> "FakeSocket":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def settimeout(self, timeout: float | None) -> None:
            timeouts.append(timeout)

        def connect(self, addr: tuple[str, int]) -> None:
            connected.append(addr)

        def send(self, data: bytes) -> int:
            sent.append(data)
            self.last_sent = data
            # Simulate both a 10 ms network exchange and an OS wall-clock jump mid-exchange.
            mono_state["ns"] += 10_000_000
            source.wall += 5_000_000
            return len(data)

        def recv(self, bufsize: int) -> bytes:
            return _pack_sntp_reply(t1_us + 30_000, t1_us + 30_000, origin=self.last_sent[40:48])

    source = FakeClockSource(wall_us=t1_us, mono_ns=0)
    monkeypatch.setattr(os, "urandom", lambda n: fixed_nonce if n == 8 else b"\x00" * n)
    monkeypatch.setattr(time, "perf_counter_ns", lambda: mono_state["ns"])
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("192.0.2.1", port))
        ],
    )
    monkeypatch.setattr(socket, "socket", FakeSocket)

    offset_ms, rtt_ms = query_sntp("ntp.example.test", timeout_s=1.5, clock=source)
    assert timeouts == [1.5]
    assert connected == [("192.0.2.1", 123)]
    assert sent == [b"\x1b" + b"\x00" * 39 + fixed_nonce]
    assert offset_ms == pytest.approx(25.0, abs=1e-3)
    assert rtt_ms == pytest.approx(10.0, abs=1e-3)


def test_query_sntp_falls_through_bad_packet_to_second_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t1_us = 1_700_000_000_000_000
    connected: list[tuple[str, int]] = []
    timeouts: list[float | None] = []
    mono_state = {"ns": 0}

    class FakeSocket:
        def __init__(self, family: int, socktype: int, proto: int) -> None:
            self.addr: tuple[str, int] = ("", 0)
            self.last_sent = b""

        def __enter__(self) -> "FakeSocket":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def settimeout(self, timeout: float | None) -> None:
            timeouts.append(timeout)

        def connect(self, addr: tuple[str, int]) -> None:
            self.addr = addr
            connected.append(addr)

        def send(self, data: bytes) -> int:
            self.last_sent = data
            mono_state["ns"] += 10_000_000
            return len(data)

        def recv(self, bufsize: int) -> bytes:
            if self.addr[0] == "192.0.2.1":
                # Bad packet from first address (wrong nonce and leap=3) -> ValueError.
                return _pack_sntp_reply(t1_us, t1_us, leap=3, origin=b"\xff" * 8)
            return _pack_sntp_reply(t1_us + 30_000, t1_us + 30_000, origin=self.last_sent[40:48])

    source = FakeClockSource(wall_us=t1_us)
    monkeypatch.setattr(time, "perf_counter_ns", lambda: mono_state["ns"])
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("192.0.2.1", port)),
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("192.0.2.2", port)),
        ],
    )
    monkeypatch.setattr(socket, "socket", FakeSocket)

    offset_ms, rtt_ms = query_sntp("ntp.example.test", timeout_s=1.5, clock=source)
    assert timeouts == [1.5, 1.5]
    assert connected == [("192.0.2.1", 123), ("192.0.2.2", 123)]
    assert offset_ms == pytest.approx(25.0, abs=1e-3)
    assert rtt_ms == pytest.approx(10.0, abs=1e-3)


def test_query_sntp_all_failing_reraises_last_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t1_us = 1_700_000_000_000_000

    class FakeSocket:
        def __init__(self, family: int, socktype: int, proto: int) -> None:
            self.addr: tuple[str, int] = ("", 0)

        def __enter__(self) -> "FakeSocket":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def settimeout(self, timeout: float | None) -> None:
            return None

        def connect(self, addr: tuple[str, int]) -> None:
            self.addr = addr

        def send(self, data: bytes) -> int:
            if self.addr[0] == "192.0.2.1":
                raise TimeoutError("first timed out")
            return len(data)

        def recv(self, bufsize: int) -> bytes:
            # Second address returns a packet that fails validation -> ValueError is last_err.
            return _pack_sntp_reply(t1_us, t1_us, mode=5, origin=b"\x00" * 8)

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("192.0.2.1", port)),
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("192.0.2.2", port)),
        ],
    )
    monkeypatch.setattr(socket, "socket", FakeSocket)

    with pytest.raises(ValueError, match="originate|mode"):
        query_sntp("ntp.example.test", timeout_s=1.5, clock=FakeClockSource(t1_us))


def test_query_sntp_empty_getaddrinfo_raises_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, type=0: [])
    with pytest.raises(OSError, match="no UDP address"):
        query_sntp("ntp.example.test", clock=FakeClockSource(0))


def test_check_clock_uses_median_and_smallest_rtt_server() -> None:
    config = ClockConfig(servers=("s1", "s2", "s3"), warn_ms=100.0, refuse_ms=250.0)
    answers = {
        "s1": (10.0, 45.0),
        "s2": (80.0, 12.0),
        "s3": (25.0, 30.0),
    }

    check = check_clock(
        config,
        clock=FakeClockSource(0),
        query=lambda server, *, timeout_s, clock: answers[server],
    )
    assert check.offset_ms == 25.0
    assert check.rtt_ms == 12.0
    assert check.server == "s2"
    assert check.verdict == "ok"
    assert check.failures == ()


def test_check_clock_even_median_and_empty_exception_message() -> None:
    config = ClockConfig(servers=("s1", "s2", "s3"), warn_ms=100.0, refuse_ms=250.0)

    def fake_query(server: str, *, timeout_s: float, clock: object) -> tuple[float, float]:
        if server == "s1":
            return (10.0, 30.0)
        if server == "s2":
            return (20.0, 10.0)
        raise TimeoutError()

    check = check_clock(config, clock=FakeClockSource(0), query=fake_query)
    assert check.offset_ms == pytest.approx(15.0)
    assert check.rtt_ms == 10.0
    assert check.server == "s2"
    assert check.verdict == "ok"
    assert check.failures == ("s3: TimeoutError",)


def test_check_clock_ignores_partial_failures_and_records_them() -> None:
    config = ClockConfig(servers=("s1", "s2", "s3"))

    def fake_query(server: str, *, timeout_s: float, clock: object) -> tuple[float, float]:
        if server == "s1":
            raise OSError("timed out")
        if server == "s3":
            raise ValueError("zero transmit")
        return (15.0, 20.0)

    check = check_clock(config, clock=FakeClockSource(0), query=fake_query)
    assert check.offset_ms == 15.0
    assert check.rtt_ms == 20.0
    assert check.server == "s2"
    assert check.verdict == "ok"
    assert len(check.failures) == 2
    assert "s1" in check.failures[0] and "timed out" in check.failures[0]
    assert "s3" in check.failures[1] and "zero transmit" in check.failures[1]


def test_check_clock_all_failing_returns_unreachable() -> None:
    config = ClockConfig(servers=("s1", "s2", "s3"))

    def fake_query(server: str, *, timeout_s: float, clock: object) -> tuple[float, float]:
        if server == "s1":
            raise TimeoutError("no answer")
        if server == "s2":
            raise OSError("network unreachable")
        raise ValueError("bad mode")

    check = check_clock(config, clock=FakeClockSource(0), query=fake_query)
    assert check.verdict == "unreachable"
    assert check.offset_ms is None
    assert check.rtt_ms is None
    assert check.server is None
    assert len(check.failures) == 3


@pytest.mark.parametrize(
    ("offset_ms", "expected"),
    [
        (0.0, "ok"),
        (100.0, "ok"),
        (-100.0, "ok"),
        (100.001, "warn"),
        (-100.001, "warn"),
        (250.0, "warn"),
        (-250.0, "warn"),
        (250.001, "refuse"),
        (-250.001, "refuse"),
    ],
)
def test_check_clock_verdict_thresholds(offset_ms: float, expected: str) -> None:
    config = ClockConfig(servers=("s1",), warn_ms=100.0, refuse_ms=250.0)
    check = check_clock(
        config,
        clock=FakeClockSource(0),
        query=lambda server, *, timeout_s, clock: (offset_ms, 5.0),
    )
    assert check.verdict == expected


@pytest.mark.parametrize(
    ("verdict", "require", "expected"),
    [
        ("ok", False, False),
        ("ok", True, False),
        ("warn", False, False),
        ("warn", True, False),
        ("unreachable", False, False),
        ("unreachable", True, False),
        ("refuse", False, False),
        ("refuse", True, True),
    ],
)
def test_should_refuse_truth_table(verdict: str, require: bool, expected: bool) -> None:
    check = ClockCheck(
        offset_ms=None if verdict == "unreachable" else 10.0,
        rtt_ms=None if verdict == "unreachable" else 5.0,
        server=None if verdict == "unreachable" else "s1",
        verdict=verdict,
        failures=(),
    )
    assert check.should_refuse(require) is expected


def test_a_large_offset_refuses_to_start() -> None:
    config = ClockConfig(servers=("s1",), warn_ms=100.0, refuse_ms=250.0)
    check = check_clock(
        config,
        clock=FakeClockSource(0),
        query=lambda server, *, timeout_s, clock: (300.0, 10.0),
    )
    assert check.verdict == "refuse"
    assert check.should_refuse(True) is True
    assert check.should_refuse(False) is False


def test_to_audit_event_fields() -> None:
    ok_check = ClockCheck(
        offset_ms=12.3456,
        rtt_ms=4.5,
        server="time.cloudflare.com",
        verdict="ok",
        failures=(),
    )
    ok_event = ok_check.to_audit_event()
    assert ok_event.operation == "clock_check"
    assert ok_event.source == "clock"
    assert ok_event.endpoint == "time.cloudflare.com"
    assert ok_event.status == STATUS_SUCCESS
    assert ok_event.destination == "offset_ms=12.346;rtt_ms=4.500;verdict=ok"
    assert ok_event.error is None
    assert datetime.fromisoformat(ok_event.timestamp_utc).tzinfo is not None

    refuse_check = ClockCheck(
        offset_ms=-310.5,
        rtt_ms=9.25,
        server="time.google.com",
        verdict="refuse",
        failures=("pool.ntp.org: TimeoutError",),
    )
    refuse_event = refuse_check.to_audit_event()
    assert refuse_event.status == STATUS_FAILURE
    assert refuse_event.endpoint == "time.google.com"
    assert refuse_event.destination == "offset_ms=-310.500;rtt_ms=9.250;verdict=refuse"
    assert refuse_event.error == "pool.ntp.org: TimeoutError"

    unreachable_check = ClockCheck(
        offset_ms=None,
        rtt_ms=None,
        server=None,
        verdict="unreachable",
        failures=("s1: err1", "s2: err2"),
    )
    unreachable_event = unreachable_check.to_audit_event()
    assert unreachable_event.status == STATUS_SUCCESS
    assert unreachable_event.endpoint == ""
    assert unreachable_event.destination == "offset_ms=na;rtt_ms=na;verdict=unreachable"
    assert unreachable_event.error == "s1: err1; s2: err2"


def test_the_clock_check_is_logged(tmp_path: Path) -> None:
    logger = AuditLogger(AuditConfig(base_dir=tmp_path))
    check = check_clock(
        ClockConfig(servers=("s1",)),
        clock=FakeClockSource(0),
        query=lambda server, *, timeout_s, clock: (12.5, 8.0),
    )
    logger.log(check.to_audit_event())
    events = logger.read_events()
    assert len(events) == 1
    assert events[0].operation == "clock_check"
    assert events[0].source == "clock"
    assert events[0].endpoint == "s1"
    assert events[0].destination == "offset_ms=12.500;rtt_ms=8.000;verdict=ok"


def test_get_clock_returns_shared_instance() -> None:
    first = get_clock()
    second = get_clock()
    assert first is second
    assert isinstance(first, ArrivalClock)
    assert isinstance(first.now_us(), int)


def test_arrival_clock_threads_non_decreasing_and_shared_get_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(clock_mod, "_shared_clock", None)
    n_threads = 8
    n_calls = 2000
    barrier = threading.Barrier(n_threads)
    clocks: list[ArrivalClock | None] = [None] * n_threads
    samples: list[list[int]] = [[] for _ in range(n_threads)]
    errors: list[BaseException | None] = [None] * n_threads

    def worker(idx: int) -> None:
        try:
            barrier.wait(timeout=10.0)
            clock = get_clock()
            clocks[idx] = clock
            thread_stamps: list[int] = []
            for _ in range(n_calls):
                thread_stamps.append(clock.now_us())
            samples[idx] = thread_stamps
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors[idx] = exc

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)
        assert not thread.is_alive()

    assert not [err for err in errors if err is not None]
    shared = get_clock()
    assert all(clock is shared for clock in clocks)
    for thread_stamps in samples:
        assert len(thread_stamps) == n_calls
        assert all(a <= b for a, b in zip(thread_stamps, thread_stamps[1:], strict=False))


def test_clock_config_defaults_env_override_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "BASEBALLPY_ENV_FILE",
        "BASEBALLPY_CLOCK_SERVERS",
        "BASEBALLPY_CLOCK_WARN_MS",
        "BASEBALLPY_CLOCK_REFUSE_MS",
        "BASEBALLPY_CLOCK_TIMEOUT_S",
        "BASEBALLPY_CLOCK_RECHECK_INTERVAL_S",
        "BASEBALLPY_CLOCK_DRIFT_WARN_MS",
    ):
        monkeypatch.delenv(var, raising=False)

    defaults = ClockConfig()
    assert defaults.servers == ("time.cloudflare.com", "time.google.com", "pool.ntp.org")
    assert defaults.warn_ms == 100.0
    assert defaults.refuse_ms == 250.0
    assert defaults.timeout_s == 2.0
    assert defaults.recheck_interval_s == 3600.0
    assert defaults.drift_warn_ms == 50.0

    monkeypatch.setenv("BASEBALLPY_CLOCK_WARN_MS", "75.5")
    overridden = ClockConfig()
    assert overridden.warn_ms == 75.5

    assert ClockConfig(warn_ms=250.0, refuse_ms=250.0).warn_ms == 250.0
    with pytest.raises(pydantic.ValidationError):
        ClockConfig(warn_ms=250.1, refuse_ms=250.0)


@pytest.mark.parametrize(
    ("prev_offset", "latest_offset", "limit_ms", "expected"),
    [
        (None, None, 50.0, False),
        (None, 100.0, 50.0, False),
        (100.0, None, 50.0, False),
        (10.0, 10.0, 50.0, False),
        (10.0, 60.0, 50.0, False),
        (60.0, 10.0, 50.0, False),
        (10.0, 60.001, 50.0, True),
        (60.001, 10.0, 50.0, True),
        (-30.0, 20.0, 50.0, False),
        (-30.0, 20.1, 50.0, True),
        (0.0, 0.0, 0.0, False),
        (0.0, 0.1, 0.0, True),
    ],
)
def test_drift_changed_truth_table(
    prev_offset: float | None,
    latest_offset: float | None,
    limit_ms: float,
    expected: bool,
) -> None:
    prev = ClockCheck(
        offset_ms=prev_offset,
        rtt_ms=None if prev_offset is None else 5.0,
        server=None if prev_offset is None else "s1",
        verdict="unreachable" if prev_offset is None else "ok",
        failures=(),
    )
    latest = ClockCheck(
        offset_ms=latest_offset,
        rtt_ms=None if latest_offset is None else 5.0,
        server=None if latest_offset is None else "s1",
        verdict="unreachable" if latest_offset is None else "ok",
        failures=(),
    )
    assert drift_changed(prev, latest, limit_ms) is expected


def test_us_to_iso_is_exact_microseconds() -> None:
    assert us_to_iso(1_700_000_000_123_456) == "2023-11-14T22:13:20.123456+00:00"
    assert us_to_iso(0) == "1970-01-01T00:00:00+00:00"
