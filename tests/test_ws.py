"""core/ws.py (ADR 146): the thin websocket layer, tested against an in-process server on localhost."""

import asyncio

import pytest
from websockets.asyncio.server import ServerConnection, serve

from baseballpy.core.ws import (
    TEXT_PING,
    TEXT_PONG,
    ConnectionClosed,
    message_bytes,
    open_socket,
    reconnecting_sockets,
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


@pytest.mark.asyncio
async def test_reconnecting_sockets_gives_a_fresh_socket_after_a_drop() -> None:
    connections = 0

    async def handler(connection: ServerConnection) -> None:
        nonlocal connections
        connections += 1
        await connection.send(f"hello {connections}")
        if connections == 1:
            await connection.close(code=1011)  # the server drops the first connection
        else:
            await asyncio.sleep(5)

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        seen: list[str] = []
        async with asyncio.timeout(20):
            async for socket in reconnecting_sockets(f"ws://127.0.0.1:{port}"):
                try:
                    async for message in socket:
                        seen.append(str(message))
                except ConnectionClosed:
                    continue
                if len(seen) >= 2:
                    break
        assert seen[:2] == ["hello 1", "hello 2"]
