"""The only module that imports ``websockets`` (ADR 146), like ``core/http.py`` for ``httpx``.

It is a thin layer: open a socket, give the library's own exponential backoff with jitter for reconnects (no
hand-written delay maths), send text, and turn what arrives into the exact bytes the journal stores. The recorder (``baseballpy record``) owns the policy: what to subscribe to, when a
silent socket is dead, what to write on a gap.

Two keepalive styles exist and the caller chooses: protocol pings (``protocol_ping=True``; the library answers the
server's pings by itself and sends its own) and the text ``PING`` that Polymarket expects (``protocol_ping=False``,
then the caller sends :data:`TEXT_PING` and reads :data:`TEXT_PONG`).
"""

from collections.abc import Generator, Mapping
from typing import Any

from websockets.asyncio.client import ClientConnection as Socket
from websockets.asyncio.client import connect
from websockets.client import backoff
from websockets.exceptions import ConnectionClosed, InvalidHandshake, WebSocketException

#: Polymarket's text keepalive
TEXT_PING = "PING"
TEXT_PONG = "PONG"

#: seconds to wait for the opening handshake
OPEN_TIMEOUT_S = 10.0
#: the largest message accepted (a full order book of a busy market is a few hundred kB)
MAX_MESSAGE_BYTES = 16 * 1024 * 1024


def _options(
    headers: Mapping[str, str] | None, protocol_ping: bool, open_timeout_s: float
) -> dict[str, Any]:
    return {
        "additional_headers": dict(headers) if headers else None,
        "open_timeout": open_timeout_s,
        "max_size": MAX_MESSAGE_BYTES,
        "ping_interval": 20.0 if protocol_ping else None,
        "ping_timeout": 20.0 if protocol_ping else None,
        # compression changes nothing we store (the journal keeps the decompressed bytes) and costs CPU
        "compression": None,
    }


def open_socket(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    protocol_ping: bool = True,
    open_timeout_s: float = OPEN_TIMEOUT_S,
) -> connect:
    """One connection: ``async with open_socket(url) as socket``."""
    return connect(url, **_options(headers, protocol_ping, open_timeout_s))


def reconnect_delays(initial_s: float = 0.5, maximum_s: float = 30.0) -> Generator[float]:
    """Seconds to wait before each reconnect attempt: the library's exponential backoff with jitter.

    A fresh generator starts again at the short delay, so the caller makes a new one after a connection that worked.
    """
    return backoff(initial_delay=initial_s, min_delay=initial_s, max_delay=maximum_s)


def message_bytes(message: str | bytes) -> bytes:
    """The bytes to journal for one received message (a text frame is stored as its UTF-8 bytes)."""
    return message.encode("utf-8") if isinstance(message, str) else bytes(message)


async def send_text(socket: Socket, text: str) -> None:
    """Send one text frame (subscription messages and the keepalive)."""
    await socket.send(text)


__all__ = [
    "MAX_MESSAGE_BYTES",
    "TEXT_PING",
    "TEXT_PONG",
    "ConnectionClosed",
    "InvalidHandshake",
    "Socket",
    "WebSocketException",
    "message_bytes",
    "open_socket",
    "reconnect_delays",
    "send_text",
]
