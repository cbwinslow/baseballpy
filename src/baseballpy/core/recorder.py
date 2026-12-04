"""Generic asyncio websocket recorder engine (OpenSpec ``market-recorder``, task 4.1)."""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import msgspec

from baseballpy.core.audit import (
    STATUS_CANCELLED,
    STATUS_FAILURE,
    STATUS_SUCCESS,
    AuditEvent,
    AuditLogger,
)
from baseballpy.core.clock import get_clock
from baseballpy.core.config import LakeConfig
from baseballpy.core.marketjournal import (
    ClockLike,
    MarketJournalWriter,
    MarketRecord,
    new_connection_id,
)
from baseballpy.core.quarantine import Quarantine, get_quarantine
from baseballpy.core.ws import (
    ConnectionClosed,
    InvalidHandshake,
    Socket,
    WebSocketException,
    message_bytes,
    open_socket,
    reconnect_delays,
    send_text,
)

logger = logging.getLogger(__name__)

DEFAULT_QUEUE_LIMIT = 1000
DEFAULT_FLUSH_INTERVAL_S = 0.05
DEFAULT_SILENCE_LIMIT_S = 30.0
DEFAULT_PING_INTERVAL_S = 10.0
QUARANTINE_DATASET = "ws_messages"

_CHECK_ERRORS = (
    ValueError,
    TypeError,
    LookupError,
    ArithmeticError,
    AttributeError,
    RuntimeError,
    msgspec.MsgspecError,
)


class ForbiddenSend(Exception):
    """Raised when an outbound frame is rejected by ``SocketSpec.allow_send``."""


def _empty_subscribe() -> tuple[str, ...]:
    """Return an empty sequence of subscription frames."""
    return ()


def _deny_send(_text: str) -> bool:
    """Default fail-closed outbound predicate."""
    return False


@dataclass(frozen=True, slots=True)
class SocketSpec:
    """Provider-agnostic configuration for one recorded websocket stream.

    Attributes:
        name: Unique logical identifier for this socket within a :class:`Recorder`.
        source: Source name used for journal paths, audit events, and quarantine entries.
        channel: Logical channel name stamped onto recorded frames.
        url: Websocket endpoint URL.
        subscribe: Callable returning initial outbound subscription frames.
        allow_send: Outbound frame allowlist predicate (defaults to fail-closed deny-all).
        headers: Optional callable returning handshake HTTP headers (never logged or journalled).
        protocol_ping: Enable websocket protocol-level PING/PONG keepalive in ``core/ws.py``.
        text_ping: Optional application-level text keepalive payload (e.g. ``"PING"``).
        text_ping_interval_s: Interval in seconds between ``text_ping`` frames.
        silence_limit_s: Optional receive-silence watchdog timeout in seconds. ``None`` (default)
            disables the recv watchdog so quiet ``protocol_ping=True`` sockets rely on the
            library's ping timeout in :mod:`baseballpy.core.ws`; text-ping sockets set a limit
            because their ``PONG`` replies arrive as ordinary messages.
        check: Optional per-frame validation callable; exceptions in ``_CHECK_ERRORS`` quarantine
            the frame without stopping the recorder.
        sequence: Optional callable extracting a monotonic integer sequence number from a frame,
            or ``None`` for unsequenced frames (such as heartbeats); exceptions in
            ``_CHECK_ERRORS`` quarantine the frame.
        resubscribe: Optional callable returning frames to re-subscribe in place on a sequence gap;
            when ``None``, the socket closes and reconnects after recording the gap.
        snapshot: Optional async callable returning REST snapshot payloads recorded after reconnect.
    """

    name: str
    source: str
    channel: str
    url: str
    subscribe: Callable[[], Sequence[str]] = _empty_subscribe
    allow_send: Callable[[str], bool] = _deny_send
    headers: Callable[[], Mapping[str, str]] | None = None
    protocol_ping: bool = True
    text_ping: str | None = None
    text_ping_interval_s: float = DEFAULT_PING_INTERVAL_S
    silence_limit_s: float | None = None
    check: Callable[[bytes], Any] | None = None
    sequence: Callable[[bytes], int | None] | None = None
    resubscribe: Callable[[], Sequence[str]] | None = None
    snapshot: Callable[[], Awaitable[Sequence[bytes]]] | None = None


@dataclass(slots=True)
class SocketStats:
    """Mutable per-socket counters returned by :meth:`Recorder.run`."""

    connections: int = 0
    messages: int = 0
    gaps: int = 0
    quarantined: int = 0
    queue_high_water: int = 0


@dataclass(slots=True)
class _SocketState:
    """Per-socket state carried across reconnects."""

    previous_connection_id: str | None = None
    last_record_us: int | None = None
    gap_reason: str = "closed"
    close_detail: str = ""


@dataclass(slots=True)
class _ActiveConn:
    """Mutable per-connection state shared across reader, pinger, and flusher."""

    conn_done: asyncio.Event = field(default_factory=asyncio.Event)
    delivered: bool = False
    reason: str = "closed"
    close_detail: str = ""
    last_record_us: int | None = None
    last_seq_us: int | None = None
    last_seq: int | None = None


@dataclass(frozen=True, slots=True)
class _AttemptResult:
    """Outcome of one connection attempt."""

    connected: bool
    delivered: bool
    reason: str


def _utc_now_iso() -> str:
    """Return the current UTC wall timestamp as an ISO 8601 string."""
    return datetime.now(UTC).isoformat()


def _encode_gap_payload(
    reason: str,
    previous_connection_id: str,
    before_us: int,
    after_us: int,
) -> bytes:
    """Serialize a compact, sorted-key JSON gap marker payload."""
    body = {
        "after_us": after_us,
        "before_us": before_us,
        "previous_connection_id": previous_connection_id,
        "reason": reason,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _quarantine_item(payload: bytes) -> str | bytes:
    """Decode UTF-8 payloads to text for readable dead letters, keeping raw bytes otherwise."""
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload


async def _shielded_to_thread(func: Callable[[], object]) -> None:
    """Run ``func()`` in a worker thread and finish it even if cancelled while waiting."""
    task = asyncio.create_task(asyncio.to_thread(func))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


async def _close_socket(socket: Socket) -> None:
    """Close ``socket`` cleanly, suppressing transport close errors."""
    with contextlib.suppress(WebSocketException, OSError):
        await socket.close()


async def _cancel_task(task: asyncio.Task[Any]) -> None:
    """Cancel ``task`` if still pending and await it, suppressing transport/cancel errors."""
    if not task.done():
        task.cancel()
    with contextlib.suppress(
        asyncio.CancelledError,
        ConnectionClosed,
        WebSocketException,
        OSError,
    ):
        await task


async def _await_connect(
    coro: Coroutine[Any, Any, Socket],
    stop: asyncio.Event,
) -> Socket | None:
    """Await a websocket handshake or cancel it immediately if ``stop`` is set."""
    enter_task = asyncio.create_task(coro)
    stop_task = asyncio.create_task(stop.wait())
    returned_socket = False
    try:
        done, _ = await asyncio.wait(
            {enter_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if enter_task not in done:
            return None
        socket = await enter_task
        returned_socket = True
        return socket
    finally:
        if not returned_socket:
            if not enter_task.done():
                enter_task.cancel()
            with contextlib.suppress(
                asyncio.CancelledError,
                OSError,
                TimeoutError,
                WebSocketException,
            ):
                await enter_task
            if enter_task.done() and not enter_task.cancelled() and enter_task.exception() is None:
                await _close_socket(enter_task.result())
        if not stop_task.done():
            stop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stop_task


def _single_forbidden(exc_group: ExceptionGroup[Any]) -> ForbiddenSend | None:
    """Return one ``ForbiddenSend`` when every leaf in ``exc_group`` is ``ForbiddenSend``."""
    found: list[ForbiddenSend] = []
    for exc in exc_group.exceptions:
        if isinstance(exc, ForbiddenSend):
            found.append(exc)
        elif isinstance(exc, ExceptionGroup):
            nested = _single_forbidden(exc)
            if nested is None:
                return None
            found.append(nested)
        else:
            return None
    return found[0] if found else None


def _first_leaf(exc_group: ExceptionGroup[Any]) -> Exception:
    """Return the first non-group leaf exception inside ``exc_group``."""
    for exc in exc_group.exceptions:
        if isinstance(exc, ExceptionGroup):
            return _first_leaf(exc)
        if isinstance(exc, Exception):
            return exc
    return exc_group


def _build_audit_event(
    operation: str,
    spec: SocketSpec,
    status: str,
    *,
    records_count: int = 0,
    duration_seconds: float = 0.0,
    destination: str = "",
    error: str | None = None,
) -> AuditEvent:
    """Build a secret-free :class:`AuditEvent` for a recorder lifecycle event."""
    return AuditEvent(
        timestamp_utc=_utc_now_iso(),
        operation=operation,
        source=spec.source,
        status=status,
        records_count=records_count,
        duration_seconds=duration_seconds,
        endpoint=spec.url,
        destination=destination,
        error=error,
    )


def _close_detail(exc: ConnectionClosed) -> str:
    """Say who closed a websocket and with which code, so the cause of a reconnect is on record."""
    received = exc.rcvd
    if received is None:
        return "connection dropped without a close frame"
    return f"server sent close code {received.code} reason {received.reason!r}"


class Recorder:
    """Generic multi-socket websocket recorder backed by :class:`MarketJournalWriter`."""

    def __init__(
        self,
        lake: LakeConfig,
        specs: Sequence[SocketSpec],
        *,
        clock: ClockLike | None = None,
        quarantine: Quarantine | None = None,
        audit: AuditLogger | None = None,
        delays: Callable[[], Iterator[float]] = reconnect_delays,
        queue_limit: int = DEFAULT_QUEUE_LIMIT,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
    ) -> None:
        if queue_limit <= 0:
            raise ValueError(f"queue_limit must be positive, got {queue_limit}")
        if flush_interval_s <= 0:
            raise ValueError(f"flush_interval_s must be positive, got {flush_interval_s}")
        names = [spec.name for spec in specs]
        if len(set(names)) != len(names):
            raise ValueError("SocketSpec names must be unique")

        self._lake = lake
        self._specs = tuple(specs)
        self._clock: ClockLike = get_clock() if clock is None else clock
        self._quarantine = get_quarantine() if quarantine is None else quarantine
        self._audit = audit
        self._delays = delays
        self._queue_limit = queue_limit
        self._flush_interval_s = flush_interval_s

    async def run(self, stop: asyncio.Event) -> dict[str, SocketStats]:
        """Run all configured sockets until ``stop`` is set or a fatal error occurs."""
        stats = {spec.name: SocketStats() for spec in self._specs}
        try:
            async with asyncio.TaskGroup() as tg:
                for spec in self._specs:
                    tg.create_task(self._run_socket(spec, stop, stats[spec.name]))
        except ExceptionGroup as eg:
            forbidden = _single_forbidden(eg)
            if forbidden is not None:
                raise forbidden from eg
            raise
        return stats

    async def _log_audit(self, event: AuditEvent) -> None:
        """Persist ``event`` on a worker thread when an :class:`AuditLogger` is configured."""
        audit = self._audit
        if audit is not None:
            await _shielded_to_thread(lambda: audit.log(event))

    async def _append_record(
        self,
        writer: MarketJournalWriter,
        stats: SocketStats,
        channel: str,
        payload: bytes,
        *,
        direction: str = "recv",
        kind: str = "message",
    ) -> MarketRecord:
        """Apply backpressure and append one record to ``writer``."""
        while writer.pending >= self._queue_limit:
            await asyncio.sleep(0.001)
        record = writer.append(channel, payload, direction=direction, kind=kind)
        pending = writer.pending
        if pending > stats.queue_high_water:
            stats.queue_high_water = pending
        return record

    async def _quarantine_frame(
        self,
        spec: SocketSpec,
        writer: MarketJournalWriter,
        stats: SocketStats,
        record: MarketRecord,
        payload: bytes,
        stage: str,
        exc: BaseException,
    ) -> None:
        """Persist a frame that failed validation or sequence parsing to quarantine."""
        stats.quarantined += 1
        await asyncio.to_thread(
            self._quarantine.write,
            spec.source,
            QUARANTINE_DATASET,
            [_quarantine_item(payload)],
            f"{stage} failed ({type(exc).__name__})",
            {
                "connection_id": writer.connection_id,
                "conn_seq": record.conn_seq,
                "socket": spec.name,
                "channel": spec.channel,
            },
        )

    async def _send_frames(
        self,
        spec: SocketSpec,
        socket: Socket,
        writer: MarketJournalWriter,
        stats: SocketStats,
        active: _ActiveConn,
        frames: Sequence[str],
    ) -> None:
        """Verify ``allow_send``, journal each frame as ``send``, and write it to ``socket``."""
        for text in frames:
            if not spec.allow_send(text):
                raise ForbiddenSend(f"socket {spec.name!r}: outbound frame rejected by allow_send")
            record = await self._append_record(
                writer,
                stats,
                spec.channel,
                text.encode("utf-8"),
                direction="send",
            )
            active.last_record_us = record.arrival_us
            await send_text(socket, text)

    async def _run_socket(
        self,
        spec: SocketSpec,
        stop: asyncio.Event,
        stats: SocketStats,
    ) -> None:
        """Maintain one socket with reconnect backoff until ``stop`` is set."""
        state = _SocketState()
        delay_iter = iter(self._delays())
        started_perf = time.perf_counter()
        stop_status = STATUS_SUCCESS
        try:
            while not stop.is_set():
                result = await self._run_connection(spec, stop, stats, state)
                if stop.is_set():
                    break
                if result.delivered:
                    delay_iter = iter(self._delays())
                delay = next(delay_iter, 30.0)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.CancelledError:
            stop_status = STATUS_CANCELLED
            raise
        except ForbiddenSend:
            stop_status = STATUS_FAILURE
            raise
        except ExceptionGroup as eg:
            stop_status = STATUS_FAILURE
            forbidden = _single_forbidden(eg)
            if forbidden is not None:
                raise forbidden from eg
            raise
        finally:
            await self._log_audit(
                _build_audit_event(
                    "ws_stop",
                    spec,
                    stop_status,
                    records_count=stats.messages,
                    duration_seconds=round(time.perf_counter() - started_perf, 4),
                )
            )

    async def _run_connection(
        self,
        spec: SocketSpec,
        stop: asyncio.Event,
        stats: SocketStats,
        state: _SocketState,
    ) -> _AttemptResult:
        """Run a single websocket connection lifecycle, flushing and closing its journal."""
        headers = spec.headers() if spec.headers is not None else None
        cm = open_socket(spec.url, headers=headers, protocol_ping=spec.protocol_ping)
        try:
            socket = await _await_connect(cm.__aenter__(), stop)
        except (OSError, TimeoutError, InvalidHandshake, WebSocketException) as exc:
            logger.warning("socket %s connect failed (%s)", spec.name, type(exc).__name__)
            return _AttemptResult(connected=False, delivered=False, reason="error")
        if socket is None:
            return _AttemptResult(connected=False, delivered=False, reason="stopped")

        try:
            conn_id = new_connection_id(self._lake, spec.source, self._clock)
            writer = MarketJournalWriter(
                self._lake,
                spec.source,
                clock=self._clock,
                connection_id=conn_id,
                auto_flush=False,
                header={"socket": spec.name, "url": spec.url},
            )
        except BaseException:
            await _close_socket(socket)
            raise

        stats.connections += 1
        active = _ActiveConn()
        try:
            await self._log_audit(
                _build_audit_event(
                    "ws_connect",
                    spec,
                    STATUS_SUCCESS,
                    destination=str(writer.path),
                )
            )
            await self._drive_connection(spec, socket, writer, stop, stats, state, active)
        except* ConnectionClosed as closed:
            active.reason = "closed"
            leaf = _first_leaf(closed)
            if isinstance(leaf, ConnectionClosed):
                active.close_detail = _close_detail(leaf)
            logger.warning("socket %s closed (%s)", spec.name, active.close_detail)
        except* (OSError, TimeoutError, InvalidHandshake, WebSocketException) as eg:
            first = _first_leaf(eg)
            logger.warning("socket %s connection error (%s)", spec.name, type(first).__name__)
            active.reason = "error"
        finally:
            active.conn_done.set()
            try:
                await _close_socket(socket)
            finally:
                await _shielded_to_thread(writer.close)
            state.previous_connection_id = writer.connection_id
            state.last_record_us = (
                active.last_record_us if active.last_record_us is not None else self._clock.now_us()
            )
            state.gap_reason = active.reason
            state.close_detail = active.close_detail
        return _AttemptResult(
            connected=True,
            delivered=active.delivered,
            reason=active.reason,
        )

    async def _drive_connection(
        self,
        spec: SocketSpec,
        socket: Socket,
        writer: MarketJournalWriter,
        stop: asyncio.Event,
        stats: SocketStats,
        state: _SocketState,
        active: _ActiveConn,
    ) -> None:
        """Write reconnect gap, subscribe, take snapshot, and run reader/flusher/pinger."""
        if state.previous_connection_id is not None:
            before_us = (
                state.last_record_us if state.last_record_us is not None else self._clock.now_us()
            )
            after_us = self._clock.now_us()
            gap_payload = _encode_gap_payload(
                state.gap_reason,
                state.previous_connection_id,
                before_us,
                after_us,
            )
            gap_rec = await self._append_record(
                writer, stats, spec.channel, gap_payload, kind="gap"
            )
            active.last_record_us = gap_rec.arrival_us
            if state.gap_reason != "sequence":
                stats.gaps += 1
                await self._log_audit(
                    _build_audit_event(
                        "ws_gap",
                        spec,
                        STATUS_SUCCESS,
                        destination=state.gap_reason,
                        error=state.close_detail or None,
                    )
                )

        await self._send_frames(spec, socket, writer, stats, active, spec.subscribe())

        try:
            async with asyncio.TaskGroup() as tg:
                if state.previous_connection_id is not None and spec.snapshot is not None:
                    tg.create_task(
                        self._snapshot_beside_reads(spec, spec.snapshot, writer, stats, active)
                    )
                tg.create_task(self._flush_loop(writer, active))
                if spec.text_ping is not None:
                    tg.create_task(self._ping_loop(spec, socket, writer, stats, active))
                tg.create_task(self._read_loop(spec, socket, writer, stop, stats, active))
        except ExceptionGroup as eg:
            forbidden = _single_forbidden(eg)
            if forbidden is not None:
                raise forbidden from eg
            raise

    async def _snapshot_beside_reads(
        self,
        spec: SocketSpec,
        snapshot: Callable[[], Awaitable[Sequence[bytes]]],
        writer: MarketJournalWriter,
        stats: SocketStats,
        active: _ActiveConn,
    ) -> None:
        """Journal the REST snapshot while the read loop runs; give up when the connection ends.

        Fetching hundreds of books takes seconds. A socket that is not read for that long is closed by
        the server as a slow consumer, so the fetch never comes before the first read (ADR 151).
        A fetch that raises is logged and audited, never fatal: the live feed is the recording and
        the snapshot only an extra (ADR 152).
        """

        async def fetch() -> Sequence[bytes]:
            return await snapshot()

        fetch_task = asyncio.create_task(fetch())
        ended_task = asyncio.create_task(active.conn_done.wait())
        try:
            await asyncio.wait({fetch_task, ended_task}, return_when=asyncio.FIRST_COMPLETED)
            if not fetch_task.done():
                return
            failure = fetch_task.exception()
            if failure is None:
                for payload in fetch_task.result():
                    await self._append_record(writer, stats, "snapshot", payload)
                return
            if isinstance(failure, ExceptionGroup):
                failure = _first_leaf(failure)
            # the type name only: an exception message may quote a request and its headers
            name = type(failure).__name__
            logger.warning("socket %s snapshot failed (%s); still recording", spec.name, name)
            await self._log_audit(
                _build_audit_event("ws_snapshot", spec, STATUS_FAILURE, error=name)
            )
        finally:
            if not fetch_task.done():
                await _cancel_task(fetch_task)
            await _cancel_task(ended_task)

    async def _flush_loop(self, writer: MarketJournalWriter, active: _ActiveConn) -> None:
        """Flush buffered journal records periodically until the connection ends."""
        while not active.conn_done.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(active.conn_done.wait(), timeout=self._flush_interval_s)
            if writer.pending > 0:
                await asyncio.to_thread(writer.flush)

    async def _ping_loop(
        self,
        spec: SocketSpec,
        socket: Socket,
        writer: MarketJournalWriter,
        stats: SocketStats,
        active: _ActiveConn,
    ) -> None:
        """Send periodic text keepalive frames when ``spec.text_ping`` is configured."""
        text = spec.text_ping
        if text is None:
            return
        while not active.conn_done.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    active.conn_done.wait(),
                    timeout=spec.text_ping_interval_s,
                )
            if active.conn_done.is_set():
                return
            if not spec.allow_send(text):
                raise ForbiddenSend(f"socket {spec.name!r}: outbound frame rejected by allow_send")
            record = await self._append_record(
                writer,
                stats,
                spec.channel,
                text.encode("utf-8"),
                direction="send",
            )
            active.last_record_us = record.arrival_us
            try:
                await send_text(socket, text)
            except (ConnectionClosed, WebSocketException, OSError):
                await _close_socket(socket)
                return

    async def _read_loop(
        self,
        spec: SocketSpec,
        socket: Socket,
        writer: MarketJournalWriter,
        stop: asyncio.Event,
        stats: SocketStats,
        active: _ActiveConn,
    ) -> None:
        """Read incoming websocket frames with optional silence watchdog until stop or drop."""
        stop_task = asyncio.create_task(stop.wait())
        recv_task: asyncio.Task[Any] | None = None
        try:
            while not stop.is_set():
                recv_task = asyncio.create_task(socket.recv())
                done, _ = await asyncio.wait(
                    {recv_task, stop_task},
                    timeout=spec.silence_limit_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if recv_task in done:
                    completed_recv = recv_task
                    recv_task = None
                    try:
                        raw_msg = await completed_recv
                        keep_going = await self._handle_message(
                            spec, socket, writer, stats, active, message_bytes(raw_msg)
                        )
                    except ConnectionClosed as closed:
                        active.reason = "closed"
                        active.close_detail = _close_detail(closed)
                        break
                    except (WebSocketException, OSError) as exc:
                        logger.warning(
                            "socket %s receive failed (%s)", spec.name, type(exc).__name__
                        )
                        active.reason = "error"
                        break
                    if not keep_going:
                        await _close_socket(socket)
                        break
                    if stop_task in done:
                        break
                    continue

                await _cancel_task(recv_task)
                recv_task = None
                if stop_task in done:
                    break
                active.reason = "silence"
                await _close_socket(socket)
                break
        finally:
            active.conn_done.set()
            if recv_task is not None:
                await _cancel_task(recv_task)
            await _cancel_task(stop_task)

    async def _handle_message(
        self,
        spec: SocketSpec,
        socket: Socket,
        writer: MarketJournalWriter,
        stats: SocketStats,
        active: _ActiveConn,
        payload: bytes,
    ) -> bool:
        """Journal one received payload, validate it, and check sequence continuity."""
        record = await self._append_record(writer, stats, spec.channel, payload)
        active.last_record_us = record.arrival_us
        stats.messages += 1

        if spec.check is not None:
            try:
                spec.check(payload)
            except _CHECK_ERRORS as exc:
                await self._quarantine_frame(spec, writer, stats, record, payload, "check", exc)
                return True

        seq: int | None = None
        if spec.sequence is not None:
            try:
                seq = spec.sequence(payload)
            except _CHECK_ERRORS as exc:
                await self._quarantine_frame(spec, writer, stats, record, payload, "sequence", exc)
                return True

        active.delivered = True

        if seq is not None:
            if active.last_seq is not None and seq != active.last_seq + 1:
                before_us = (
                    active.last_seq_us if active.last_seq_us is not None else record.arrival_us
                )
                after_us = record.arrival_us
                gap_payload = _encode_gap_payload(
                    "sequence",
                    writer.connection_id,
                    before_us,
                    after_us,
                )
                gap_rec = await self._append_record(
                    writer, stats, spec.channel, gap_payload, kind="gap"
                )
                active.last_record_us = gap_rec.arrival_us
                stats.gaps += 1
                await self._log_audit(
                    _build_audit_event(
                        "ws_gap",
                        spec,
                        STATUS_SUCCESS,
                        destination="sequence",
                    )
                )
                if spec.resubscribe is None:
                    active.reason = "sequence"
                    return False
                await self._send_frames(spec, socket, writer, stats, active, spec.resubscribe())
                active.last_seq = None
                active.last_seq_us = None
            else:
                active.last_seq = seq
                active.last_seq_us = record.arrival_us

        return True


__all__ = [
    "DEFAULT_FLUSH_INTERVAL_S",
    "DEFAULT_PING_INTERVAL_S",
    "DEFAULT_QUEUE_LIMIT",
    "DEFAULT_SILENCE_LIMIT_S",
    "QUARANTINE_DATASET",
    "ForbiddenSend",
    "Recorder",
    "SocketSpec",
    "SocketStats",
]
