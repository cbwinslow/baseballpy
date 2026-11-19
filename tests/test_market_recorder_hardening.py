"""Hardening tests for the generic market websocket recorder (OpenSpec ``market-recorder``, task 4.1)."""

import asyncio
import contextlib
import gc
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from itertools import repeat
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from baseballpy.core.config import MARKET_WS_DIRNAME, LakeConfig, QuarantineConfig
from baseballpy.core.marketjournal import MarketJournalWriter, MarketRecord, read_market_journal
from baseballpy.core.quarantine import Quarantine
from baseballpy.core.recorder import Recorder, SocketSpec
from baseballpy.core.ws import Socket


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


def _fast_delays() -> Iterator[float]:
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
    delays: Callable[[], Iterator[float]] = _fast_delays,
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
        delays=delays,
        flush_interval_s=flush_interval_s,
    )
    return lake, quarantine, active_clock, recorder


def _parse_seq(payload: bytes) -> int | None:
    data = json.loads(payload.decode("utf-8"))
    val = data.get("seq")
    return val if isinstance(val, int) else None


@pytest.mark.asyncio
async def test_resubscribe_failure_reconnects_without_stopping_other_socket(
    tmp_path: Path,
) -> None:
    gap_conns = 0
    gap_reconnected = asyncio.Event()
    healthy_count = 0
    healthy_done = asyncio.Event()

    def on_gap_msg(payload: bytes) -> None:
        if json.loads(payload.decode("utf-8")).get("seq") == 10:
            gap_reconnected.set()

    def on_healthy_msg(payload: bytes) -> None:
        nonlocal healthy_count
        healthy_count += 1
        if healthy_count == 5:
            healthy_done.set()

    async def gap_handler(connection: ServerConnection) -> None:
        nonlocal gap_conns
        gap_conns += 1
        await connection.recv()
        if gap_conns == 1:
            for seq in (1, 2, 5):
                await connection.send(json.dumps({"seq": seq}))
            await connection.close()
        else:
            await connection.send(json.dumps({"seq": 10}))
            await connection.wait_closed()

    async def healthy_handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(5):
            await connection.send(f"healthy-{i}")
            await asyncio.sleep(0.01)
        await connection.wait_closed()

    async with _ws_server(gap_handler) as gap_url, _ws_server(healthy_handler) as good_url:
        gap_spec = SocketSpec(
            name="gap-sock",
            source="kalshi",
            channel="orderbook",
            url=gap_url,
            subscribe=lambda: ["SUB:book"],
            allow_send=lambda text: text.startswith(("SUB", "RESUB")),
            check=on_gap_msg,
            sequence=_parse_seq,
            resubscribe=lambda: ["RESUB:book"],
        )
        good_spec = SocketSpec(
            name="healthy-sock",
            source="polymarket",
            channel="market",
            url=good_url,
            subscribe=lambda: ["SUB:market"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_healthy_msg,
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [gap_spec, good_spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await gap_reconnected.wait()
                await healthy_done.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats["gap-sock"].connections == 2
    assert stats["healthy-sock"].connections == 1
    assert stats["healthy-sock"].messages == 5
    good_journals = _read_journals(lake, "polymarket")
    assert len(good_journals) == 1
    healthy_recv = [
        r.payload for r in good_journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert healthy_recv == [f"healthy-{i}".encode() for i in range(5)]


@pytest.mark.asyncio
async def test_sequence_value_error_quarantines_and_keeps_running(tmp_path: Path) -> None:
    got_after = asyncio.Event()

    def parse_seq(payload: bytes) -> int | None:
        data = json.loads(payload.decode("utf-8"))
        val = data.get("seq")
        if val == 2:
            got_after.set()
        return val if isinstance(val, int) else None

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        await connection.send(json.dumps({"seq": 1}))
        await connection.send("not-json-garbage")
        await connection.send(json.dumps({"seq": 2}))
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="kalshi-bad-seq",
            source="kalshi",
            channel="orderbook",
            url=url,
            subscribe=lambda: ["SUB:book"],
            allow_send=lambda text: text.startswith("SUB"),
            sequence=parse_seq,
        )
        lake, quarantine, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_after.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 1
    assert stats[spec.name].quarantined == 1
    assert stats[spec.name].gaps == 0
    assert stats[spec.name].messages == 3

    journals = _read_journals(lake, "kalshi")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [
        json.dumps({"seq": 1}).encode("utf-8"),
        b"not-json-garbage",
        json.dumps({"seq": 2}).encode("utf-8"),
    ]
    q_files = list(quarantine.config.quarantine_dir.rglob("*.jsonl"))
    assert len(q_files) == 1
    assert "not-json-garbage" in q_files[0].read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_quiet_protocol_ping_socket_is_not_disconnected(tmp_path: Path) -> None:
    got_after = asyncio.Event()

    def on_msg(payload: bytes) -> None:
        if payload == b"after-quiet":
            got_after.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        await connection.send("initial")
        await asyncio.sleep(1.5)
        await connection.send("after-quiet")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="kalshi-quiet",
            source="kalshi",
            channel="ticker",
            url=url,
            subscribe=lambda: ["SUB:quiet"],
            allow_send=lambda text: text.startswith("SUB"),
            protocol_ping=True,
            check=on_msg,
        )
        assert spec.silence_limit_s is None
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await got_after.wait()
                await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 1
    assert stats[spec.name].gaps == 0
    assert stats[spec.name].messages == 2
    journals = _read_journals(lake, "kalshi")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [b"initial", b"after-quiet"]


@pytest.mark.asyncio
async def test_frame_arriving_together_with_stop_is_journalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()
    orig_recv = Socket.recv

    # Trigger stop in the same event-loop turn that recv() delivers the target frame so both
    # recv_task and stop_task are in ``done`` when asyncio.wait(..., FIRST_COMPLETED) resumes.
    async def recv_and_stop(self: Socket) -> str | bytes:
        msg = await orig_recv(self)
        if msg == "final-with-stop":
            stop.set()
        return msg

    monkeypatch.setattr(Socket, "recv", recv_and_stop)

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        await connection.send("final-with-stop")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-stop-race",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:1"],
            allow_send=lambda text: text.startswith("SUB"),
        )
        lake, _, _, recorder = _make_recorder(tmp_path, [spec])
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].messages == 1
    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [b"final-with-stop"]


@pytest.mark.asyncio
async def test_sequence_gap_stamps_ignore_pong_and_write_old_journal_when_no_resub(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    # Part 1: resubscribe configured, PONG between seq=2 and seq=5.
    got_resumed = asyncio.Event()

    def on_resub_msg(payload: bytes) -> None:
        if payload != b"PONG" and json.loads(payload.decode("utf-8")).get("seq") == 6:
            got_resumed.set()

    async def resub_handler(connection: ServerConnection) -> None:
        await connection.recv()
        for seq in (1, 2):
            await connection.send(json.dumps({"seq": seq}))
        await connection.send("PONG")
        await connection.send(json.dumps({"seq": 5}))
        async for msg in connection:
            if msg == "RESUB:1":
                await connection.send(json.dumps({"seq": 6}))

    async with _ws_server(resub_handler) as url:
        spec = SocketSpec(
            name="kalshi-stamps-resub",
            source="kalshi",
            channel="orderbook",
            url=url,
            subscribe=lambda: ["SUB:book"],
            allow_send=lambda text: text.startswith(("SUB", "RESUB")),
            check=on_resub_msg,
            sequence=lambda p: None if p == b"PONG" else _parse_seq(p),
            resubscribe=lambda: ["RESUB:1"],
        )
        lake1, _, _, recorder1 = _make_recorder(tmp_path / "resub", [spec])
        stop1 = asyncio.Event()
        task1 = asyncio.create_task(recorder1.run(stop1))
        try:
            async with asyncio.timeout(10):
                await got_resumed.wait()
                await asyncio.sleep(0.02)
                stop1.set()
                await task1
        finally:
            if not task1.done():
                task1.cancel()

    journals1 = _read_journals(lake1, "kalshi")
    assert len(journals1) == 1
    recs1 = journals1[0][2]
    seq2_rec = next(r for r in recs1 if r.payload == json.dumps({"seq": 2}).encode("utf-8"))
    pong_rec = next(r for r in recs1 if r.payload == b"PONG")
    seq5_rec = next(r for r in recs1 if r.payload == json.dumps({"seq": 5}).encode("utf-8"))
    gap_rec = next(r for r in recs1 if r.kind == "gap")
    assert seq2_rec.arrival_us < pong_rec.arrival_us < seq5_rec.arrival_us
    gap_body = json.loads(gap_rec.payload.decode("utf-8"))
    assert gap_body["reason"] == "sequence"
    assert gap_body["before_us"] == seq2_rec.arrival_us
    assert gap_body["after_us"] == seq5_rec.arrival_us

    # Part 2: resubscribe=None writes the marker in the old journal and keeps reason="sequence".
    conn_count = 0
    got_reconnected = asyncio.Event()

    def on_reconnect_msg(payload: bytes) -> None:
        if payload != b"PONG" and json.loads(payload.decode("utf-8")).get("seq") == 100:
            got_reconnected.set()

    async def no_resub_handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        if conn_count == 1:
            for seq in (1, 2):
                await connection.send(json.dumps({"seq": seq}))
            await connection.send("PONG")
            await connection.send(json.dumps({"seq": 5}))
            await connection.wait_closed()
        else:
            await connection.send(json.dumps({"seq": 100}))
            await connection.wait_closed()

    async with _ws_server(no_resub_handler) as url2:
        spec2 = SocketSpec(
            name="kalshi-stamps-no-resub",
            source="kalshi",
            channel="orderbook",
            url=url2,
            subscribe=lambda: ["SUB:book"],
            allow_send=lambda text: text.startswith("SUB"),
            check=on_reconnect_msg,
            sequence=lambda p: None if p == b"PONG" else _parse_seq(p),
            resubscribe=None,
        )
        lake2, _, _, recorder2 = _make_recorder(tmp_path / "noresub", [spec2])
        stop2 = asyncio.Event()
        task2 = asyncio.create_task(recorder2.run(stop2))
        try:
            async with asyncio.timeout(10):
                await got_reconnected.wait()
                await asyncio.sleep(0.02)
                stop2.set()
                stats2 = await task2
        finally:
            if not task2.done():
                task2.cancel()

    assert stats2[spec2.name].gaps == 1
    journals2 = _read_journals(lake2, "kalshi")
    assert len(journals2) == 2
    old_recs = journals2[0][2]
    new_recs = journals2[1][2]
    old_seq2 = next(r for r in old_recs if r.payload == json.dumps({"seq": 2}).encode("utf-8"))
    old_seq5 = next(r for r in old_recs if r.payload == json.dumps({"seq": 5}).encode("utf-8"))
    old_gaps = [r for r in old_recs if r.kind == "gap"]
    assert len(old_gaps) == 1
    old_gap = json.loads(old_gaps[0].payload.decode("utf-8"))
    assert old_gap["reason"] == "sequence"
    assert old_gap["before_us"] == old_seq2.arrival_us
    assert old_gap["after_us"] == old_seq5.arrival_us
    assert new_recs[1].kind == "gap"
    assert json.loads(new_recs[1].payload.decode("utf-8"))["reason"] == "sequence"


@pytest.mark.asyncio
async def test_bad_frames_and_drops_do_not_reset_backoff(tmp_path: Path) -> None:
    factory_calls = 0
    conn_count = 0
    enough_drops = asyncio.Event()

    def counting_delays() -> Iterator[float]:
        nonlocal factory_calls
        factory_calls += 1
        return repeat(0.01)

    def reject_all(_payload: bytes) -> None:
        raise ValueError("always invalid")

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        await connection.recv()
        await connection.send(f"bad-{conn_count}")
        await connection.close()
        if conn_count >= 5:
            enough_drops.set()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-bad-loop",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:1"],
            allow_send=lambda text: text.startswith("SUB"),
            check=reject_all,
        )
        _, _, _, recorder = _make_recorder(tmp_path, [spec], delays=counting_delays)
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await enough_drops.wait()
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections >= 4
    assert stats[spec.name].quarantined >= 4
    assert factory_calls == 1


@pytest.mark.asyncio
async def test_append_always_precedes_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call_order: list[tuple[str, bytes]] = []
    orig_append = MarketJournalWriter.append
    seen = 0
    all_seen = asyncio.Event()

    def spy_append(
        self: MarketJournalWriter,
        channel: str,
        payload: bytes,
        *,
        direction: str = "recv",
        kind: str = "message",
    ) -> MarketRecord:
        if direction == "recv" and kind == "message":
            call_order.append(("append", payload))
        return orig_append(self, channel, payload, direction=direction, kind=kind)

    monkeypatch.setattr(MarketJournalWriter, "append", spy_append)

    def spy_check(payload: bytes) -> None:
        nonlocal seen
        call_order.append(("check", payload))
        seen += 1
        if seen == 3:
            all_seen.set()

    async def handler(connection: ServerConnection) -> None:
        await connection.recv()
        for i in range(3):
            await connection.send(f"m{i}")
        await connection.wait_closed()

    async with _ws_server(handler) as url:
        spec = SocketSpec(
            name="poly-order",
            source="polymarket",
            channel="market",
            url=url,
            subscribe=lambda: ["SUB:1"],
            allow_send=lambda text: text.startswith("SUB"),
            check=spy_check,
        )
        _, _, _, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                await all_seen.wait()
                await asyncio.sleep(0.02)
                stop.set()
                await task
        finally:
            if not task.done():
                task.cancel()

    assert call_order == [
        ("append", b"m0"),
        ("check", b"m0"),
        ("append", b"m1"),
        ("check", b"m1"),
        ("append", b"m2"),
        ("check", b"m2"),
    ]


@pytest.mark.asyncio
async def test_cancelling_run_with_pending_recv_leaves_no_unretrieved_exception(
    tmp_path: Path,
) -> None:
    loop = asyncio.get_running_loop()
    old_handler = loop.get_exception_handler()
    loop_errors: list[dict[str, Any]] = []

    def capture_handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        loop_errors.append(context)

    loop.set_exception_handler(capture_handler)
    try:
        seen = 0
        got_five = asyncio.Event()

        def on_msg(_payload: bytes) -> None:
            nonlocal seen
            seen += 1
            if seen == 5:
                got_five.set()

        async def handler(connection: ServerConnection) -> None:
            await connection.recv()
            for i in range(5):
                await connection.send(f"keep-{i}")
            await connection.wait_closed()

        async with _ws_server(handler) as url:
            spec = SocketSpec(
                name="poly-cancel-pending",
                source="polymarket",
                channel="market",
                url=url,
                subscribe=lambda: ["SUB:1"],
                allow_send=lambda text: text.startswith("SUB"),
                check=on_msg,
            )
            lake, _, _, recorder = _make_recorder(tmp_path, [spec], flush_interval_s=5.0)
            stop = asyncio.Event()
            task = asyncio.create_task(recorder.run(stop))
            try:
                async with asyncio.timeout(10):
                    await got_five.wait()
                    await asyncio.sleep(0.05)
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            finally:
                if not task.done():
                    task.cancel()

        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(old_handler)

    assert loop_errors == []
    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    recv_payloads = [
        r.payload for r in journals[0][2] if r.kind == "message" and r.direction == "recv"
    ]
    assert recv_payloads == [f"keep-{i}".encode() for i in range(5)]
