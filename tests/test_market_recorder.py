"""Tests for the generic market websocket recorder (OpenSpec ``market-recorder``, task 4.1)."""

import ast
import asyncio
import contextlib
import json
import logging
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from itertools import repeat
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from baseballpy.core.audit import AuditLogger
from baseballpy.core.config import MARKET_WS_DIRNAME, AuditConfig, LakeConfig, QuarantineConfig
from baseballpy.core.hostlock import HostBusyError
from baseballpy.core.marketjournal import MarketJournalWriter, MarketRecord, read_market_journal
from baseballpy.core.quarantine import Quarantine
from baseballpy.core.recorder import ForbiddenSend, Recorder, SocketSpec, SocketStats

_ORDER_ROUTE_RE = re.compile(
    r"(?i)(/orders|/portfolio|create_order|batch_orders|cancel_order|place_order)"
)
_ROOT = Path(__file__).resolve().parent.parent


class _FakeClock:
    """Thread-safe counting microsecond clock for tests (satisfies ``ClockLike``)."""

    def __init__(self, start_us: int = 1_700_000_000_000_000, step_us: int = 1) -> None:
        self._next_us = start_us
        self._step_us = step_us
        self._lock = threading.Lock()
        self.issued: list[int] = []

    def now_us(self) -> int:
        with self._lock:
            value = self._next_us
            self._next_us += self._step_us
            self.issued.append(value)
            return value


@asynccontextmanager
async def _ws_server(
    handler: Callable[[ServerConnection], Awaitable[None]],
) -> AsyncIterator[str]:
    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


def _tiny_delays() -> AsyncIterator[float]:  # pragma: no cover - unused alias guard
    raise NotImplementedError


def _fast_delays() -> Any:
    return repeat(0.01)


def _read_journals(
    lake: LakeConfig, source: str
) -> list[tuple[Path, dict[str, Any], list[MarketRecord]]]:
    root = lake.raw_root / source / MARKET_WS_DIRNAME
    if not root.is_dir():
        return []
    loaded: list[tuple[Path, dict[str, Any], list[MarketRecord]]] = []
    for path in sorted(root.rglob("*.journal.zst")):
        records, good_bytes = read_market_journal(path)
        assert good_bytes == path.stat().st_size
        assert records and records[0].kind == "header"
        header = json.loads(records[0].payload.decode("utf-8"))
        loaded.append((path, header, records))
    loaded.sort(key=lambda item: (int(item[1]["started_us"]), item[0].name))
    return loaded


def _make_recorder(
    tmp_path: Path,
    specs: list[SocketSpec],
    *,
    clock: _FakeClock | None = None,
    audit: AuditLogger | None = None,
    queue_limit: int = 1000,
    flush_interval_s: float = 0.02,
) -> tuple[LakeConfig, Quarantine, _FakeClock, Recorder]:
    lake = LakeConfig(home=tmp_path)
    quarantine = Quarantine(QuarantineConfig(base_dir=tmp_path))
    active_clock = clock or _FakeClock()
    recorder = Recorder(
        lake,
        specs,
        clock=active_clock,
        quarantine=quarantine,
        audit=audit,
        delays=_fast_delays,
        queue_limit=queue_limit,
        flush_interval_s=flush_interval_s,
    )
    return lake, quarantine, active_clock, recorder


@pytest.mark.asyncio
async def test_every_message_is_journalled_before_it_is_used(tmp_path: Path) -> None:
    expected = [f"msg-{i}" for i in range(5)]
    seen = 0
    all_seen = asyncio.Event()

    def track(payload: bytes) -> None:
        nonlocal seen
        seen += 1
        if seen == len(expected):
            all_seen.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        for item in expected:
            await connection.send(item)
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-market",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:1"],
            allow_send=lambda text: text.startswith("SUB"),
            check=track,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task: asyncio.Task[dict[str, SocketStats]] = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await all_seen.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 1
    assert stats[spec.name].messages == 5
    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    _, header, records = journals[0]
    assert header["socket"] == "poly-market"
    assert header["url"] == url

    recv_records = [r for r in records if r.kind == "message" and r.direction == "recv"]
    assert [r.payload for r in recv_records] == [item.encode("utf-8") for item in expected]
    assert all(r.channel == "market" for r in recv_records)
    stamps = [r.arrival_us for r in records]
    assert all(a <= b for a, b in zip(stamps, stamps[1:], strict=False))


@pytest.mark.asyncio
async def test_a_dropped_socket_reconnects_and_writes_a_gap_marker(tmp_path: Path) -> None:
    conn_count = 0
    subs_by_conn: list[list[str]] = []
    got_second = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        if payload == b"after-drop":
            got_second.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        sub = await connection.recv()
        subs_by_conn.append([str(sub)])
        if idx == 1:
            await connection.send("before-drop-1")
            await connection.send("before-drop-2")
            await connection.close()
        else:
            await connection.send("after-drop")
            await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="kalshi-ticker",
            source="kalshi",
            channel="ticker",
            url=url,
            subscribe=lambda: ["SUB:ticker"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_second.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 2
    assert stats[spec.name].gaps == 1
    assert subs_by_conn == [["SUB:ticker"], ["SUB:ticker"]]

    journals = _read_journals(lake, "kalshi")
    assert len(journals) == 2
    _, h1, r1 = journals[0]
    _, h2, r2 = journals[1]
    assert h1["connection_id"] != h2["connection_id"]

    assert r2[1].kind == "gap"
    gap = json.loads(r2[1].payload.decode("utf-8"))
    assert gap["reason"] == "closed"
    assert gap["previous_connection_id"] == h1["connection_id"]
    assert gap["before_us"] == r1[-1].arrival_us
    assert gap["before_us"] <= gap["after_us"] <= r2[1].arrival_us

    recv1 = [r.payload for r in r1 if r.kind == "message" and r.direction == "recv"]
    recv2 = [r.payload for r in r2 if r.kind == "message" and r.direction == "recv"]
    assert recv1 == [b"before-drop-1", b"before-drop-2"]
    assert recv2 == [b"after-drop"]


@pytest.mark.asyncio
async def test_silence_triggers_the_watchdog(tmp_path: Path) -> None:
    conn_count = 0
    got_second = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        if payload == b"awake":
            got_second.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        if idx == 1:
            # Accept and consume frames silently (ignore everything, send nothing).
            async for _ in connection:
                pass
        else:
            await connection.recv()
            await connection.send("awake")
            await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="silent-sock",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:silent"],
            allow_send=lambda text: text.startswith("SUB") or text == "PING",
            protocol_ping=False,
            text_ping="PING",
            text_ping_interval_s=0.1,
            silence_limit_s=0.3,
            check=on_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_second.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections >= 2
    assert stats[spec.name].gaps >= 1
    journals = _read_journals(lake, "polymarket")
    assert len(journals) >= 2
    _, _, r2 = journals[1]
    assert r2[1].kind == "gap"
    gap = json.loads(r2[1].payload.decode("utf-8"))
    assert gap["reason"] == "silence"
    assert any(r.payload == b"awake" and r.direction == "recv" for r in r2)


@pytest.mark.asyncio
async def test_a_sequence_gap_resubscribes_and_writes_a_marker(tmp_path: Path) -> None:
    server_msgs: list[str] = []
    got_resumed = asyncio.Event()

    def parse_seq(payload: bytes) -> int | None:
        data = json.loads(payload.decode("utf-8"))
        val = data.get("seq")
        return val if isinstance(val, int) else None

    def on_msg(payload: bytes) -> None:
        if json.loads(payload.decode("utf-8")).get("seq") == 6:
            got_resumed.set()

    async def handler(connection: ServerConnection) -> None:
        sub = await connection.recv()
        server_msgs.append(str(sub))
        for seq in (1, 2, 5):
            await connection.send(json.dumps({"seq": seq}))
        async for msg in connection:
            server_msgs.append(str(msg))
            if msg == "RESUB:1":
                await connection.send(json.dumps({"seq": 6}))

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="kalshi-book",
            source="kalshi",
            channel="orderbook",
            url=url,
            subscribe=lambda: ["SUB:book"],
            allow_send=lambda text: text.startswith(("SUB", "RESUB")),
            check=on_msg,
            sequence=parse_seq,
            resubscribe=lambda: ["RESUB:1"],
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_resumed.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 1
    assert stats[spec.name].gaps == 1
    assert server_msgs == ["SUB:book", "RESUB:1"]

    journals = _read_journals(lake, "kalshi")
    assert len(journals) == 1
    _, _, records = journals[0]
    gaps = [r for r in records if r.kind == "gap"]
    assert len(gaps) == 1
    assert json.loads(gaps[0].payload.decode("utf-8"))["reason"] == "sequence"
    recv_seqs = [
        json.loads(r.payload.decode("utf-8"))["seq"]
        for r in records
        if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_seqs == [1, 2, 5, 6]
    send_frames = [r.payload for r in records if r.kind == "message" and r.direction == "send"]
    assert send_frames == [b"SUB:book", b"RESUB:1"]


@pytest.mark.asyncio
async def test_a_sequence_gap_without_resubscribe_reconnects(tmp_path: Path) -> None:
    conn_count = 0
    got_reconnected = asyncio.Event()

    def parse_seq(payload: bytes) -> int | None:
        data = json.loads(payload.decode("utf-8"))
        val = data.get("seq")
        return val if isinstance(val, int) else None

    def on_msg(payload: bytes) -> None:
        if json.loads(payload.decode("utf-8")).get("seq") == 100:
            got_reconnected.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        await connection.recv()
        if idx == 1:
            for seq in (1, 2, 5):
                await connection.send(json.dumps({"seq": seq}))
            await connection.wait_closed()
        else:
            await connection.send(json.dumps({"seq": 100}))
            await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="kalshi-book-no-resub",
            source="kalshi",
            channel="orderbook",
            url=url,
            subscribe=lambda: ["SUB:book"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
            sequence=parse_seq,
            resubscribe=None,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_reconnected.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 2
    assert stats[spec.name].gaps == 1
    journals = _read_journals(lake, "kalshi")
    assert len(journals) == 2
    _, _, r2 = journals[1]
    assert r2[1].kind == "gap"
    assert json.loads(r2[1].payload.decode("utf-8"))["reason"] == "sequence"
    assert any(
        r.kind == "message"
        and r.direction == "recv"
        and json.loads(r.payload.decode("utf-8")).get("seq") == 100
        for r in r2
    )


@pytest.mark.asyncio
async def test_a_bad_message_is_quarantined_and_still_journalled(tmp_path: Path) -> None:
    got_good = asyncio.Event()

    def check_payload(payload: bytes) -> None:
        if payload == b"garbage":
            raise ValueError("corrupt frame")
        if payload == b"good-next":
            got_good.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        await connection.send("garbage")
        await connection.send("good-next")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-check",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:1"],
            allow_send=lambda text: text.startswith("SUB"),
            check=check_payload,
        )
        lake, quarantine, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_good.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 1
    assert stats[spec.name].quarantined == 1

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    _, header, records = journals[0]
    recv_records = [r for r in records if r.kind == "message" and r.direction == "recv"]
    assert [r.payload for r in recv_records] == [b"garbage", b"good-next"]

    q_files = list(quarantine.config.quarantine_dir.rglob("*.jsonl"))
    assert len(q_files) == 1
    entries = [
        json.loads(line) for line in q_files[0].read_text(encoding="utf-8").splitlines() if line
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["source"] == "polymarket"
    assert entry["dataset"] == "ws_messages"
    assert "garbage" in str(entry["payload"])
    assert entry["context"]["connection_id"] == header["connection_id"]
    assert entry["context"]["conn_seq"] == recv_records[0].conn_seq


@pytest.mark.asyncio
async def test_a_slow_disk_slows_the_reader_and_drops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_flush = MarketJournalWriter.flush

    def slow_flush(self: MarketJournalWriter) -> None:
        time.sleep(0.05)
        orig_flush(self)

    monkeypatch.setattr(MarketJournalWriter, "flush", slow_flush)

    total_frames = 200
    seen = 0
    all_seen = asyncio.Event()

    def count_msg(payload: bytes) -> None:
        nonlocal seen
        seen += 1
        if seen == total_frames:
            all_seen.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(total_frames):
            await connection.send(f"frame-{i:03d}")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-burst",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:burst"],
            allow_send=lambda text: text.startswith("SUB"),
            check=count_msg,
        )
        lake, _, _, recorder = _make_recorder(
            tmp_path, [spec], queue_limit=20, flush_interval_s=0.01
        )
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await all_seen.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].messages == total_frames
    assert stats[spec.name].queue_high_water <= 21
    journals = _read_journals(lake, "polymarket")
    recv_payloads = [
        r.payload
        for _, _, recs in journals
        for r in recs
        if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [f"frame-{i:03d}".encode() for i in range(total_frames)]


@pytest.mark.asyncio
async def test_stop_flushes_everything(tmp_path: Path) -> None:
    count = 0
    got_all = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        nonlocal count
        count += 1
        if count == 8:
            got_all.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(8):
            await connection.send(f"stop-{i}")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-stop",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:stop"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec], flush_interval_s=5.0)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_all.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [f"stop-{i}".encode() for i in range(8)]


@pytest.mark.asyncio
async def test_cancelling_run_flushes_everything(tmp_path: Path) -> None:
    count = 0
    got_all = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        nonlocal count
        count += 1
        if count == 8:
            got_all.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(8):
            await connection.send(f"ctrlc-{i}")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-cancel",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:cancel"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec], flush_interval_s=5.0)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_all.wait()
                await asyncio.sleep(0.02)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        finally:
            if not task.done():
                task.cancel()

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [f"ctrlc-{i}".encode() for i in range(8)]


@pytest.mark.asyncio
async def test_only_allowlisted_messages_are_sent(tmp_path: Path) -> None:
    allowed_received: list[str] = []
    ping_seen = asyncio.Event()

    async def allowed_handler(connection: ServerConnection) -> None:
        async for msg in connection:
            text = str(msg)
            allowed_received.append(text)
            if text == "PING":
                await connection.send("PONG")
                ping_seen.set()

    async with _ws_server(allowed_handler) as url:
        spec = SocketSpec(
            name="poly-allow",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:a", "SUB:b"],
            allow_send=lambda text: text.startswith("SUB") or text == "PING",
            protocol_ping=False,
            text_ping="PING",
            text_ping_interval_s=0.05,
        )
        _, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await ping_seen.wait()
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    assert allowed_received[:2] == ["SUB:a", "SUB:b"]
    assert "PING" in allowed_received
    assert all(t.startswith("SUB") or t == "PING" for t in allowed_received)

    forbidden_received: list[str] = []

    async def forbidden_handler(connection: ServerConnection) -> None:
        async for msg in connection:
            forbidden_received.append(str(msg))

    async with _ws_server(forbidden_handler) as bad_url:
        bad_spec = SocketSpec(
            name="poly-forbidden",
            source="polymarket",
            channel="market",
            url=bad_url,
            subscribe=lambda: ["SUB:ok", "ORDER:place"],
            allow_send=lambda text: text.startswith("SUB"),
        )
        _, _, _, bad_recorder = _make_recorder(tmp_path / "bad", [bad_spec])
        bad_stop = asyncio.Event()
        with pytest.raises(ForbiddenSend):
            async with asyncio.timeout(10):
                await bad_recorder.run(bad_stop)

    assert "ORDER:place" not in forbidden_received
    assert all(t.startswith("SUB") for t in forbidden_received)


@pytest.mark.asyncio
async def test_text_ping_is_sent_on_its_interval_and_the_pong_is_journalled(
    tmp_path: Path,
) -> None:
    pings_seen: list[str] = []
    pongs_received = 0
    two_pongs = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        nonlocal pongs_received
        if payload == b"PONG":
            pongs_received += 1
            if pongs_received >= 2:
                two_pongs.set()

    async def handler(connection: ServerConnection) -> None:
        async for msg in connection:
            if msg == "PING":
                pings_seen.append("PING")
                await connection.send("PONG")

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-ping",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:ping"],
            allow_send=lambda text: text.startswith("SUB") or text == "PING",
            protocol_ping=False,
            text_ping="PING",
            text_ping_interval_s=0.1,
            silence_limit_s=5.0,
            check=on_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await two_pongs.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    assert len(pings_seen) >= 2
    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    records = journals[0][2]
    sent_pings = [r for r in records if r.direction == "send" and r.payload == b"PING"]
    recv_pongs = [r for r in records if r.direction == "recv" and r.payload == b"PONG"]
    assert len(sent_pings) >= 2
    assert len(recv_pongs) >= 2


@pytest.mark.asyncio
async def test_no_secret_reaches_any_file(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    seen_headers: list[dict[str, str]] = []
    conn_count = 0
    got_second = asyncio.Event()

    def check_payload(payload: bytes) -> None:
        if payload == b"bad-secret-run":
            raise ValueError("rejected payload")
        if payload == b"ok-after":
            got_second.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        assert connection.request is not None
        seen_headers.append(
            {
                "key": connection.request.headers.get("KALSHI-ACCESS-KEY", ""),
                "sig": connection.request.headers.get("KALSHI-ACCESS-SIGNATURE", ""),
            }
        )
        await connection.recv()
        if conn_count == 1:
            await connection.send("bad-secret-run")
            await connection.close()
        else:
            await connection.send("ok-after")
            await connection.wait_closed()

    audit = AuditLogger(AuditConfig(base_dir=tmp_path))

    with caplog.at_level(logging.DEBUG, logger="baseballpy"):
        async with _ws_server(handler) as url:
            spec = SocketSpec(
                name="kalshi-secret",
                source="kalshi",
                channel="ticker",
                url=url,
                subscribe=lambda: ["SUB:ticker"],
                allow_send=lambda text: text.startswith("SUB"),
                headers=lambda: {
                    "KALSHI-ACCESS-KEY": "FAKEKEYID123",
                    "KALSHI-ACCESS-SIGNATURE": "FAKESIG456",
                },
                check=check_payload,
            )
            lake, quarantine, _, recorder = _make_recorder(tmp_path, [spec], audit=audit)
            stop = asyncio.Event()
            task = asyncio.create_task(recorder.run(stop))
            try:
                async with asyncio.timeout(10):
                    await got_second.wait()
                    await asyncio.sleep(0.02)
                    stop.set()
                    await task
            finally:
                if not task.done():
                    task.cancel()

    assert len(seen_headers) == 2
    assert all(h == {"key": "FAKEKEYID123", "sig": "FAKESIG456"} for h in seen_headers)
    assert audit.log_path.is_file()
    assert list(quarantine.config.quarantine_dir.rglob("*.jsonl"))

    secret_bytes = (b"FAKEKEYID123", b"FAKESIG456")
    for path in tmp_path.rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        for needle in secret_bytes:
            assert needle not in raw, f"secret leaked into {path}"

    for _, header, records in _read_journals(lake, "kalshi"):
        header_text = json.dumps(header)
        assert "FAKEKEYID123" not in header_text
        assert "FAKESIG456" not in header_text
        for rec in records:
            for needle in secret_bytes:
                assert needle not in rec.payload
                assert needle not in rec.channel.encode("utf-8")

    assert "FAKEKEYID123" not in caplog.text
    assert "FAKESIG456" not in caplog.text


def test_no_order_route_is_imported() -> None:
    recorder_path = _ROOT / "src" / "baseballpy" / "core" / "recorder.py"
    assert recorder_path.is_file(), f"missing {recorder_path}"

    ws_paths = sorted((_ROOT / "src" / "baseballpy" / "sources").glob("*/ws.py"))
    for path in (recorder_path, *ws_paths):
        text = path.read_text(encoding="utf-8")
        match = _ORDER_ROUTE_RE.search(text)
        assert match is None, f"forbidden order route {match.group(0)!r} in {path}"

    tree = ast.parse(recorder_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("baseballpy.sources"), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith("baseballpy.sources"), node.module


@pytest.mark.asyncio
async def test_two_sockets_run_side_by_side_and_one_failing_does_not_stop_the_other(
    tmp_path: Path,
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed_sock:
        closed_sock.bind(("127.0.0.1", 0))
        closed_port = closed_sock.getsockname()[1]

    healthy_count = 0
    healthy_done = asyncio.Event()

    def on_healthy(payload: bytes) -> None:
        nonlocal healthy_count
        healthy_count += 1
        if healthy_count == 5:
            healthy_done.set()

    async def healthy_handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(5):
            await connection.send(f"healthy-{i}")
        await connection.wait_closed()

    async with _ws_server(healthy_handler) as good_url:
        bad_spec = SocketSpec(
            name="bad-sock",
            source="kalshi",
            channel="ticker",
            url=f"ws://127.0.0.1:{closed_port}",
            subscribe=lambda: ["SUB:bad"],
            allow_send=lambda text: text.startswith("SUB"),
        )
        good_spec = SocketSpec(
            name="good-sock",
            source="polymarket",
            channel="market",
            url=good_url,
            subscribe=lambda: ["SUB:good"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_healthy,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [bad_spec, good_spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await healthy_done.wait()
                await asyncio.sleep(0.05)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats["good-sock"].connections == 1
    assert stats["good-sock"].messages == 5
    assert stats["bad-sock"].connections == 0
    assert stats["bad-sock"].messages == 0

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [f"healthy-{i}".encode() for i in range(5)]


@pytest.mark.asyncio
async def test_the_stamp_comes_from_the_injected_clock(tmp_path: Path) -> None:
    clock = _FakeClock(start_us=1_700_000_000_000_000, step_us=10)
    count = 0
    got_all = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        nonlocal count
        count += 1
        if count == 3:
            got_all.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(3):
            await connection.send(f"tick-{i}")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="clock-sock",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:clock"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec], clock=clock)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_all.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    path, _, records = journals[0]
    assert path.parent.name == "2023-11-14"
    issued_set = set(clock.issued)
    assert all(r.arrival_us in issued_set for r in records)
    stamps = [r.arrival_us for r in records]
    assert stamps == sorted(stamps)
    assert len(set(stamps)) == len(stamps)


@pytest.mark.asyncio
async def test_reconnect_awaits_snapshot_only_after_first_connect(tmp_path: Path) -> None:
    conn_count = 0
    snapshot_calls = 0
    got_reconnected = asyncio.Event()

    async def take_snapshot() -> list[bytes]:
        nonlocal snapshot_calls
        snapshot_calls += 1
        return [b'{"book":1}', b'{"book":2}']

    def on_msg(payload: bytes) -> None:
        if payload == b"after":
            got_reconnected.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        if conn_count == 1:
            await connection.send("first")
            await connection.close()
        else:
            await connection.send("after")
            await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-snap",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:snap"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
            snapshot=take_snapshot,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_reconnected.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    assert snapshot_calls == 1
    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 2
    assert not [r for r in journals[0][2] if r.channel == "snapshot"]
    snaps = [r for r in journals[1][2] if r.channel == "snapshot"]
    assert [r.payload for r in snaps] == [b'{"book":1}', b'{"book":2}']


@pytest.mark.asyncio
async def test_live_messages_are_read_while_the_snapshot_is_still_running(tmp_path: Path) -> None:
    conn_count = 0
    cancelled = False
    got_live = asyncio.Event()

    async def never_returns() -> list[bytes]:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled = True
            raise
        return []

    def on_msg(payload: bytes) -> None:
        if payload == b"after":
            got_live.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        if conn_count == 1:
            await connection.send("first")
            await connection.close()
        else:
            await connection.send("after")
            await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-slow-snap",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:snap"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
            snapshot=never_returns,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_live.wait()
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    assert cancelled
    journals = _read_journals(lake, "polymarket")
    assert b"after" in [r.payload for r in journals[1][2]]


@pytest.mark.asyncio
async def test_a_failing_snapshot_is_audited_and_recording_continues(tmp_path: Path) -> None:
    conn_count = 0
    failed = asyncio.Event()
    got_late = asyncio.Event()

    async def busy_snapshot() -> list[bytes]:
        failed.set()
        raise HostBusyError("another process is downloading from this host")

    def on_msg(payload: bytes) -> None:
        if payload == b"late":
            got_late.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        if conn_count == 1:
            await connection.send("first")
            await connection.close()
        else:
            await failed.wait()
            await asyncio.sleep(0.05)
            await connection.send("late")
            await connection.wait_closed()

    audit = AuditLogger(AuditConfig(base_dir=tmp_path))
    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-busy-snap",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:snap"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
            snapshot=busy_snapshot,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec], audit=audit)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_late.wait()
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    assert conn_count == 2
    assert b"late" in [r.payload for r in _read_journals(lake, "polymarket")[1][2]]
    events = [
        json.loads(line)
        for path in tmp_path.rglob("audit.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    snapshots = [e for e in events if e["operation"] == "ws_snapshot"]
    assert [e["status"] for e in snapshots] == ["FAILURE"]
    assert "HostBusyError" in snapshots[0]["error"]


@pytest.mark.asyncio
async def test_audit_records_connect_gap_and_stop(tmp_path: Path) -> None:
    conn_count = 0
    got_second = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        if payload == b"second":
            got_second.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        if conn_count == 1:
            await connection.send("first")
            await connection.close()
        else:
            await connection.send("second")
            await connection.wait_closed()

    audit = AuditLogger(AuditConfig(base_dir=tmp_path))

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-audit",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:audit"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
        )
        _, _, _, recorder = _make_recorder(tmp_path, [spec], audit=audit)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_second.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    events = audit.read_events(source="polymarket")
    ops = [e.operation for e in events]
    assert ops.count("ws_connect") == 2
    assert ops.count("ws_gap") == 1
    assert ops.count("ws_stop") == 1
    assert all(e.endpoint == url for e in events)


@pytest.mark.asyncio
async def test_gap_audit_records_the_close_code_the_server_sent(tmp_path: Path) -> None:
    """A reconnect must say why: the server's close code and reason go into the gap audit record."""
    conn_count = 0
    got_second = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        if payload == b"second":
            got_second.set()

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        if conn_count == 1:
            await connection.send("first")
            await connection.close(code=1013, reason="try again later")
        else:
            await connection.send("second")
            await connection.wait_closed()

    audit = AuditLogger(AuditConfig(base_dir=tmp_path))

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-close-code",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:code"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_msg,
        )
        _, _, _, recorder = _make_recorder(tmp_path, [spec], audit=audit)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_second.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    gaps = [e for e in audit.read_events(source="polymarket") if e.operation == "ws_gap"]
    assert len(gaps) == 1
    assert gaps[0].error is not None
    assert "1013" in gaps[0].error and "try again later" in gaps[0].error
