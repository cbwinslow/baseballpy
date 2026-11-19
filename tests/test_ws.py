"""core/ws.py (ADR 146): the thin websocket layer, tested against an in-process server on localhost."""

import pytest
from websockets.asyncio.server import ServerConnection, serve

from baseballpy.core.ws import (
    TEXT_PING,
    TEXT_PONG,
    message_bytes,
    open_socket,
    reconnect_delays,
    send_text,
)


def test_message_bytes_is_exact_for_text_and_binary() -> None:
    assert message_bytes("héllo") == "héllo".encode()
    assert message_bytes(b"\x00\xff") == b"\x00\xff"
    assert message_bytes("") == b""


@pytest.mark.asyncio
async def test_a_text_ping_gets_a_text_pong_and_messages_arrive_as_sent() -> None:
    async def handler(connection: ServerConnection) -> None:
        async for message in connection:
            if message == TEXT_PING:
                await connection.send(TEXT_PONG)
            else:
                await connection.send(message)

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with open_socket(f"ws://127.0.0.1:{port}", protocol_ping=False) as socket:
            await send_text(socket, TEXT_PING)
            assert await socket.recv() == TEXT_PONG
            await send_text(socket, '{"a":1}')
            assert message_bytes(await socket.recv()) == b'{"a":1}'


def test_reconnect_delays_start_short_and_stay_below_the_maximum() -> None:
    delays = reconnect_delays(0.5, 4.0)
    first = [next(delays) for _ in range(12)]
    assert all(0.0 < d <= 4.0 for d in first)
    assert first[-1] > first[0] or first[0] == 4.0  # it grows to the maximum
    assert next(reconnect_delays(0.5, 30.0)) < 5.0  # a fresh generator starts short again
