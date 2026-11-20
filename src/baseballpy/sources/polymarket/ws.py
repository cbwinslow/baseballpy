"""Polymarket websocket definitions and subscription planner for the market recorder.

Defines :class:`~baseballpy.core.recorder.SocketSpec` builders for the Polymarket CLOB market
channel and the sports score channel, frame validators, outbound allowlists, REST book snapshot
resync, and Gamma event filtering. Never imports ``websockets`` directly (only
:mod:`baseballpy.core.ws` may) and contains no order-execution routes.
"""

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import msgspec

from baseballpy.core.http import HttpClient, HttpStatusError, TransportError
from baseballpy.core.recorder import SocketSpec
from baseballpy.core.ws import TEXT_PING, TEXT_PONG
from baseballpy.sources.polymarket.endpoints import CLOB_BASE, EVENTS

logger = logging.getLogger(__name__)

SOURCE = "polymarket"
MARKET_URL: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
SPORTS_URL: str = "wss://sports-api.polymarket.com/ws"

MARKET_SPEC_NAME = "polymarket-market"
SPORTS_SPEC_NAME = "polymarket-sports"
MARKET_CHANNEL = "market"
SPORTS_CHANNEL = "sports"
BOOK_URL = f"{CLOB_BASE}/book"

MAX_TOKENS_PER_SOCKET = 500
DEFAULT_MAX_PER_FRAME = MAX_TOKENS_PER_SOCKET
DEFAULT_TEXT_PING_INTERVAL_S = 10.0
DEFAULT_SILENCE_LIMIT_S = 30.0
SNAPSHOT_CONCURRENCY = 8
EVENT_LOOKBACK_HOURS = 12.0
DEFAULT_EVENT_PAGES = 10

_PONG_BYTES = TEXT_PONG.encode("ascii")
#: ``custom_feature_enabled`` makes the server also send ``best_bid_ask``, ``new_market`` and ``market_resolved``
#: (the official AsyncAPI spec, ADR 150); without it those events are never sent.
CUSTOM_FEATURE_KEY = "custom_feature_enabled"
_ALLOWED_SEND_KEYS = frozenset({"assets_ids", "type", "operation", CUSTOM_FEATURE_KEY})
_ALLOWED_OPERATIONS = frozenset({"subscribe", "unsubscribe"})


def allow_market_send(text: str) -> bool:
    """Return ``True`` only for ``PING`` and valid Polymarket market subscription frames."""
    if text == TEXT_PING:
        return True
    try:
        parsed = msgspec.json.decode(text)
    except (msgspec.DecodeError, TypeError):
        return False
    if not isinstance(parsed, dict):
        return False
    if not set(parsed).issubset(_ALLOWED_SEND_KEYS):
        return False
    if CUSTOM_FEATURE_KEY in parsed and not isinstance(parsed[CUSTOM_FEATURE_KEY], bool):
        return False
    assets = parsed.get("assets_ids")
    if (
        not isinstance(assets, list)
        or not assets
        or not all(isinstance(item, str) and bool(item.strip()) for item in assets)
    ):
        return False
    if ("type" in parsed) == ("operation" in parsed):
        return False
    if "type" in parsed:
        return bool(parsed["type"] == "market")
    return parsed["operation"] in _ALLOWED_OPERATIONS


def check_market_frame(payload: bytes) -> None:
    """Validate one inbound frame from the Polymarket market channel.

    Accepts the exact ``b"PONG"`` keepalive reply, a JSON object, or a JSON list of JSON objects;
    raises :class:`ValueError` otherwise.
    """
    if payload == _PONG_BYTES:
        return
    try:
        decoded = msgspec.json.decode(payload)
    except msgspec.DecodeError as exc:
        raise ValueError("market frame is not valid JSON or PONG") from exc
    if isinstance(decoded, dict):
        return
    if isinstance(decoded, list) and all(isinstance(item, dict) for item in decoded):
        return
    raise ValueError(
        f"market frame must be a JSON object or list of objects, got {type(decoded).__name__}"
    )


def check_sports_frame(payload: bytes) -> None:
    """Validate one inbound frame from the Polymarket sports channel (must be a JSON object)."""
    try:
        decoded = msgspec.json.decode(payload)
    except msgspec.DecodeError as exc:
        raise ValueError("sports frame is not valid JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"sports frame must be a JSON object, got {type(decoded).__name__}")


def _normalize_token_ids(token_ids: Sequence[str]) -> tuple[str, ...]:
    """Validate non-blank token IDs and deduplicate them while preserving order."""
    for token_id in token_ids:
        if not token_id.strip():
            raise ValueError("token_ids must not contain blank values")
    return tuple(dict.fromkeys(token_ids))


def _validate_token_limit(value: int, label: str) -> None:
    """Ensure ``value`` lies within ``1..MAX_TOKENS_PER_SOCKET``."""
    if value <= 0 or value > MAX_TOKENS_PER_SOCKET:
        raise ValueError(f"{label} must be in 1..{MAX_TOKENS_PER_SOCKET}, got {value}")


def _encode_subscribe_frames(token_ids: tuple[str, ...], max_per_frame: int) -> tuple[str, ...]:
    """Encode ``token_ids`` into initial ``market`` and follow-up ``subscribe`` compact JSON frames."""
    if not token_ids:
        return ()
    frames: list[str] = []
    for index, start in enumerate(range(0, len(token_ids), max_per_frame)):
        chunk = list(token_ids[start : start + max_per_frame])
        body: dict[str, Any] = (
            {"assets_ids": chunk, "type": "market", CUSTOM_FEATURE_KEY: True}
            if index == 0
            else {"assets_ids": chunk, "operation": "subscribe", CUSTOM_FEATURE_KEY: True}
        )
        frames.append(json.dumps(body, separators=(",", ":")))
    return tuple(frames)


async def _fetch_book(http: HttpClient, token_id: str) -> bytes | None:
    """Fetch one REST book snapshot and ensure its body decodes to a JSON object."""
    try:
        result = await http.get(BOOK_URL, params={"token_id": token_id})
    except HttpStatusError as exc:
        if exc.status == 404:
            # a finished market has no order book any more: expected, not a failure
            logger.info("polymarket token %s has no order book (HTTP 404)", token_id)
        else:
            logger.warning(
                "polymarket book snapshot failed for token %s (HttpStatusError, HTTP %s)",
                token_id,
                exc.status,
            )
        return None
    except (TransportError, OSError, TimeoutError) as exc:
        logger.warning(
            "polymarket book snapshot failed for token %s (%s)",
            token_id,
            type(exc).__name__,
        )
        return None
    try:
        decoded = msgspec.json.decode(result.content)
    except (msgspec.DecodeError, TypeError) as exc:
        logger.warning(
            "polymarket book snapshot invalid for token %s (%s)",
            token_id,
            type(exc).__name__,
        )
        return None
    if not isinstance(decoded, dict):
        logger.warning(
            "polymarket book snapshot invalid for token %s (%s)",
            token_id,
            type(decoded).__name__,
        )
        return None
    return result.content


def market_spec(
    token_ids: Sequence[str],
    http: HttpClient,
    *,
    name: str = MARKET_SPEC_NAME,
    max_per_frame: int = DEFAULT_MAX_PER_FRAME,
    url: str = MARKET_URL,
    text_ping_interval_s: float = DEFAULT_TEXT_PING_INTERVAL_S,
    silence_limit_s: float = DEFAULT_SILENCE_LIMIT_S,
) -> SocketSpec:
    """Build one :class:`SocketSpec` for up to ``MAX_TOKENS_PER_SOCKET`` CLOB market tokens.

    Deduplicates ``token_ids`` in order and raises :class:`ValueError` on blank IDs, empty token
    lists, or more than ``MAX_TOKENS_PER_SOCKET`` unique tokens. Callers planning from a list that
    may be empty or larger than ``MAX_TOKENS_PER_SOCKET`` should use :func:`market_specs`, which
    skips creating a spec when there are no tokens and shards larger lists across sockets.
    """
    if not name.strip():
        raise ValueError("socket name must not be blank")
    _validate_token_limit(max_per_frame, "max_per_frame")
    frozen_ids = _normalize_token_ids(token_ids)
    if not frozen_ids:
        raise ValueError("token_ids must not be empty")
    if len(frozen_ids) > MAX_TOKENS_PER_SOCKET:
        raise ValueError(
            f"at most {MAX_TOKENS_PER_SOCKET} tokens per socket, got {len(frozen_ids)}"
        )

    def _subscribe() -> tuple[str, ...]:
        return _encode_subscribe_frames(frozen_ids, max_per_frame)

    async def _snapshot() -> list[bytes]:
        worker_count = min(SNAPSHOT_CONCURRENCY, len(frozen_ids))
        results: list[bytes | None] = [None] * len(frozen_ids)
        queue: asyncio.Queue[int] = asyncio.Queue()
        for index in range(len(frozen_ids)):
            queue.put_nowait(index)

        async def _worker() -> None:
            while True:
                try:
                    index = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    results[index] = await _fetch_book(http, frozen_ids[index])
                finally:
                    queue.task_done()

        async with asyncio.TaskGroup() as tg:
            for _ in range(worker_count):
                tg.create_task(_worker())

        valid_bodies = [body for body in results if body is not None]
        if not valid_bodies:
            logger.warning("all book snapshots failed (%d tokens)", len(frozen_ids))
            return []
        return valid_bodies

    return SocketSpec(
        name=name,
        source=SOURCE,
        channel=MARKET_CHANNEL,
        url=url,
        subscribe=_subscribe,
        allow_send=allow_market_send,
        protocol_ping=False,
        text_ping=TEXT_PING,
        text_ping_interval_s=text_ping_interval_s,
        silence_limit_s=silence_limit_s,
        check=check_market_frame,
        snapshot=_snapshot,
    )


def market_specs(
    token_ids: Sequence[str],
    http: HttpClient,
    *,
    max_per_socket: int = MAX_TOKENS_PER_SOCKET,
    max_per_frame: int = DEFAULT_MAX_PER_FRAME,
    url: str = MARKET_URL,
    text_ping_interval_s: float = DEFAULT_TEXT_PING_INTERVAL_S,
    silence_limit_s: float = DEFAULT_SILENCE_LIMIT_S,
) -> list[SocketSpec]:
    """Build sharded :class:`SocketSpec` instances for ``token_ids`` within socket limits.

    Deduplicates ``token_ids`` in order and rejects blank IDs. Skips creating any spec (returns
    ``[]``) when there are no tokens. A single shard keeps :data:`MARKET_SPEC_NAME`; multiple
    shards are named ``polymarket-market-0``, ``polymarket-market-1``, and so on.
    """
    _validate_token_limit(max_per_socket, "max_per_socket")
    _validate_token_limit(max_per_frame, "max_per_frame")
    frozen_ids = _normalize_token_ids(token_ids)
    if not frozen_ids:
        return []
    shards = [
        frozen_ids[start : start + max_per_socket]
        for start in range(0, len(frozen_ids), max_per_socket)
    ]
    if len(shards) == 1:
        return [
            market_spec(
                shards[0],
                http,
                name=MARKET_SPEC_NAME,
                max_per_frame=max_per_frame,
                url=url,
                text_ping_interval_s=text_ping_interval_s,
                silence_limit_s=silence_limit_s,
            )
        ]
    return [
        market_spec(
            shard,
            http,
            name=f"{MARKET_SPEC_NAME}-{index}",
            max_per_frame=max_per_frame,
            url=url,
            text_ping_interval_s=text_ping_interval_s,
            silence_limit_s=silence_limit_s,
        )
        for index, shard in enumerate(shards)
    ]


def sports_spec(*, url: str = SPORTS_URL) -> SocketSpec:
    """Build the :class:`SocketSpec` for the Polymarket live sports-scores websocket."""
    return SocketSpec(
        name=SPORTS_SPEC_NAME,
        source=SOURCE,
        channel=SPORTS_CHANNEL,
        url=url,
        protocol_ping=True,
        text_ping=None,
        silence_limit_s=None,
        check=check_sports_frame,
    )


def _is_aware_datetime(value: datetime) -> bool:
    """Return ``True`` when ``value`` carries a concrete UTC offset."""
    return value.tzinfo is not None and value.utcoffset() is not None


def _utc_datetime(value: datetime) -> datetime:
    """Normalize ``value`` to an aware UTC ``datetime`` (naive values assumed UTC)."""
    return value.astimezone(UTC) if _is_aware_datetime(value) else value.replace(tzinfo=UTC)


def _parse_timestamp(raw: object) -> datetime | None:
    """Parse an ISO 8601 string or ``datetime`` into an aware UTC ``datetime``."""
    if isinstance(raw, datetime):
        return _utc_datetime(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return _utc_datetime(parsed)
    return None


def _parse_token_ids(raw: object) -> list[str] | None:
    """Decode Gamma ``clobTokenIds`` (JSON text list or list) into non-blank token strings."""
    if isinstance(raw, str):
        if not raw.strip():
            return None
        try:
            decoded: object = msgspec.json.decode(raw)
        except msgspec.DecodeError:
            return None
    elif isinstance(raw, list):
        decoded = raw
    else:
        return None
    if not isinstance(decoded, list):
        return None
    tokens: list[str] = []
    for item in decoded:
        if not isinstance(item, str) or not item.strip():
            return None
        tokens.append(item)
    return tokens


def select_tokens(
    events: Iterable[Mapping[str, Any]],
    *,
    now: datetime,
    horizon_hours: float = 30.0,
) -> list[str]:
    """Select ordered, deduplicated CLOB token IDs for open active markets near ``now``."""
    if not _is_aware_datetime(now):
        raise ValueError("now must be timezone-aware")
    now_utc = now.astimezone(UTC)
    window_start = now_utc - timedelta(hours=EVENT_LOOKBACK_HOURS)
    window_end = now_utc + timedelta(hours=horizon_hours)
    selected: list[str] = []
    seen: set[str] = set()

    for event in events:
        if not isinstance(event, Mapping):
            logger.debug("polymarket select_tokens: skipping non-mapping event")
            continue
        if (
            event.get("closed")
            or event.get("archived")
            or event.get("ended")
            or event.get("active") is False
        ):
            continue
        markets = event.get("markets")
        if not isinstance(markets, list):
            logger.debug("polymarket select_tokens: event %r missing markets list", event.get("id"))
            continue
        for market in markets:
            if not isinstance(market, Mapping):
                logger.debug("polymarket select_tokens: skipping non-mapping market")
                continue
            if (
                market.get("closed")
                or market.get("archived")
                or not market.get("active")
                or market.get("enableOrderBook") is False
            ):
                continue
            when = _parse_timestamp(market.get("gameStartTime")) or _parse_timestamp(
                market.get("endDate")
            )
            if when is None:
                logger.debug(
                    "polymarket select_tokens: market %r has missing or malformed timestamp",
                    market.get("id"),
                )
                continue
            if not (window_start <= when <= window_end):
                continue
            tokens = _parse_token_ids(market.get("clobTokenIds"))
            if tokens is None:
                logger.debug(
                    "polymarket select_tokens: market %r has malformed clobTokenIds",
                    market.get("id"),
                )
                continue
            for token_id in tokens:
                if token_id not in seen:
                    seen.add(token_id)
                    selected.append(token_id)
    return selected


async def fetch_open_events(
    http: HttpClient,
    tag_id: int,
    *,
    pages: int = DEFAULT_EVENT_PAGES,
) -> list[dict[str, Any]]:
    """Fetch up to ``pages`` keyset pages of open Gamma events for ``tag_id``."""
    if pages < 0:
        raise ValueError(f"pages must be non-negative, got {pages}")
    collected: list[dict[str, Any]] = []
    cursor = ""
    seen_cursors: set[str] = set()
    url = EVENTS.host_base + EVENTS.path
    for _ in range(pages):
        params: dict[str, str] = {
            "tag_id": str(tag_id),
            "closed": "false",
            "limit": str(EVENTS.page_limit),
        }
        if cursor:
            params[EVENTS.cursor_param] = cursor
        result = await http.get(url, params=params)
        payload = result.json()
        if not isinstance(payload, dict) or not isinstance(payload.get(EVENTS.records), list):
            raise ValueError(f"polymarket {EVENTS.path}: no {EVENTS.records!r} list")
        batch = payload[EVENTS.records]
        collected.extend(item for item in batch if isinstance(item, dict))
        cursor = str(payload.get(EVENTS.cursor_key) or "")
        if not cursor or not batch:
            break
        if cursor in seen_cursors:
            logger.warning(
                "polymarket %s repeated cursor %r after %d events; stopping",
                EVENTS.path,
                cursor,
                len(collected),
            )
            cursor = ""
            break
        seen_cursors.add(cursor)
    else:
        if cursor:
            logger.warning(
                "polymarket %s reached %d-page limit with cursor still returned (%d events)",
                EVENTS.path,
                pages,
                len(collected),
            )
    return collected


__all__ = [
    "DEFAULT_EVENT_PAGES",
    "MARKET_URL",
    "MAX_TOKENS_PER_SOCKET",
    "SOURCE",
    "SPORTS_URL",
    "allow_market_send",
    "check_market_frame",
    "check_sports_frame",
    "fetch_open_events",
    "market_spec",
    "market_specs",
    "select_tokens",
    "sports_spec",
]
