"""Kalshi websocket definitions and subscription planner for the market recorder.

Defines :class:`~baseballpy.core.recorder.SocketSpec` builders for Kalshi's ``ticker``,
``trade``, and ``orderbook_delta`` channels, frame validators, outbound allowlists, and market
selection helpers. Never imports ``websockets`` directly (only :mod:`baseballpy.core.ws` may),
reads no credentials itself, and contains no order-execution routes.
"""

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import msgspec

from baseballpy.core.config import KALSHI_HOST
from baseballpy.core.http import HttpClient
from baseballpy.core.recorder import SocketSpec
from baseballpy.sources.kalshi.endpoints import BY_NAME, KALSHI_BASE

logger = logging.getLogger(__name__)

SOURCE = "kalshi"
WS_PATH = "/trade-api/ws/v2"
WS_URL: str = f"wss://{KALSHI_HOST}{WS_PATH}"

#: Socket kind -> Kalshi websocket channel name.
CHANNELS: dict[str, str] = {
    "ticker": "ticker",
    "trade": "trade",
    "book": "orderbook_delta",
    "lifecycle": "market_lifecycle_v2",
}

#: channels that take no ``market_tickers`` (they carry every market; the official spec says a ticker filter is not supported)
GLOBAL_KINDS: frozenset[str] = frozenset({"lifecycle"})
DEFAULT_KINDS: tuple[str, ...] = ("ticker", "trade", "book", "lifecycle")
_GLOBAL_CHANNELS = frozenset(CHANNELS[kind] for kind in GLOBAL_KINDS)
#: frame types the official spec gives a ``seq`` (besides ``orderbook_*``): one without it is damaged. The four
#: lifecycle-channel types share one gapless counter per ``sid``
_SEQUENCED_TYPES = frozenset(
    {"trade", "market_lifecycle_v2", "event_lifecycle", "milestone_updated", "event_fee_update"}
)

DEFAULT_MAX_TICKERS_PER_SOCKET = 100
MARKET_LOOKBACK_HOURS = 12.0
DEFAULT_MARKET_PAGES = 5

_ALLOWED_TOP_KEYS = frozenset({"id", "cmd", "params"})
_ALLOWED_COMMANDS = frozenset(
    {"subscribe", "unsubscribe", "update_subscription", "list_subscriptions"}
)
_ALLOWED_CHANNELS = frozenset(CHANNELS.values())
_ALLOWED_SUBSCRIBE_PARAMS = frozenset({"channels", "market_tickers"})
_ALLOWED_UPDATE_PARAMS = frozenset({"sids", "market_tickers", "action"})
_ALLOWED_UPDATE_ACTIONS = frozenset({"add_markets", "delete_markets"})
_ACTIVE_STATUSES = frozenset({"open", "active"})


class HeaderSigner(Protocol):
    """Protocol for an object that signs Kalshi websocket handshake requests."""

    def headers(self, method: str, url: str) -> dict[str, str]:
        """Return signed authentication headers for ``method`` and ``url``."""
        ...


def _is_int(value: object) -> bool:
    """Return ``True`` when ``value`` is an ``int`` and not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_int_list(value: object, *, non_empty: bool = True) -> bool:
    """Return ``True`` when ``value`` is a list of non-boolean integers."""
    if not isinstance(value, list):
        return False
    if non_empty and not value:
        return False
    return all(_is_int(item) for item in value)


def _is_non_blank_str_list(value: object, *, non_empty: bool = True) -> bool:
    """Return ``True`` when ``value`` is a list of non-blank strings."""
    if not isinstance(value, list):
        return False
    if non_empty and not value:
        return False
    return all(isinstance(item, str) and bool(item) and item == item.strip() for item in value)


def _valid_subscribe_params(params: object) -> bool:
    """Validate ``subscribe`` command parameters."""
    if isinstance(params, dict) and set(params) == {"channels"}:
        channels_only = params["channels"]  # a global channel takes no tickers
        return (
            isinstance(channels_only, list)
            and bool(channels_only)
            and all(isinstance(item, str) and item in _GLOBAL_CHANNELS for item in channels_only)
        )
    if not isinstance(params, dict) or set(params) != _ALLOWED_SUBSCRIBE_PARAMS:
        return False
    channels = params["channels"]
    if (
        not isinstance(channels, list)
        or not channels
        or not all(isinstance(item, str) and item in _ALLOWED_CHANNELS for item in channels)
    ):
        return False
    return _is_non_blank_str_list(params["market_tickers"])


def _valid_update_params(params: object) -> bool:
    """Validate ``update_subscription`` command parameters."""
    if not isinstance(params, dict) or not params:
        return False
    if not set(params).issubset(_ALLOWED_UPDATE_PARAMS):
        return False
    if "sids" in params and not _is_int_list(params["sids"]):
        return False
    if "market_tickers" in params and not _is_non_blank_str_list(params["market_tickers"]):
        return False
    if "sids" not in params:
        return False
    # an action names what to do with the tickers: both must be present
    return not (
        "action" in params
        and (params["action"] not in _ALLOWED_UPDATE_ACTIONS or "market_tickers" not in params)
    )


def allow_kalshi_send(text: str) -> bool:
    """Return ``True`` only for read-only Kalshi subscription management commands."""
    try:
        parsed = msgspec.json.decode(text)
    except (msgspec.DecodeError, TypeError):
        return False
    if not isinstance(parsed, dict):
        return False
    if not set(parsed).issubset(_ALLOWED_TOP_KEYS):
        return False
    command_id = parsed.get("id")
    if not isinstance(command_id, int) or isinstance(command_id, bool) or command_id <= 0:
        return False
    cmd = parsed.get("cmd")
    if not isinstance(cmd, str) or cmd not in _ALLOWED_COMMANDS:
        return False
    if cmd == "subscribe":
        return _valid_subscribe_params(parsed.get("params"))
    if cmd == "unsubscribe":
        params = parsed.get("params")
        return isinstance(params, dict) and set(params) == {"sids"} and _is_int_list(params["sids"])
    if cmd == "update_subscription":
        return _valid_update_params(parsed.get("params"))
    # list_subscriptions
    if "params" not in parsed:
        return True
    params = parsed["params"]
    return isinstance(params, dict) and not params


def _decode_kalshi_frame(payload: bytes) -> dict[str, Any]:
    """Decode one inbound Kalshi frame and require a JSON object with a string ``type``."""
    try:
        decoded = msgspec.json.decode(payload)
    except (msgspec.DecodeError, TypeError) as exc:
        raise ValueError("kalshi frame is not valid JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"kalshi frame must be a JSON object, got {type(decoded).__name__}")
    frame_type = decoded.get("type")
    if not isinstance(frame_type, str) or not frame_type.strip():
        raise ValueError("kalshi frame missing string 'type'")
    return decoded


def check_kalshi_frame(payload: bytes) -> None:
    """Validate one inbound frame from a Kalshi websocket (JSON object with string ``type``)."""
    _decode_kalshi_frame(payload)


def kalshi_sequence(payload: bytes) -> int | None:
    """Return the frame's integer ``seq``, else ``None``.

    Any frame that carries one counts, so a message type Kalshi adds later cannot look like a gap.
    """
    decoded = _decode_kalshi_frame(payload)
    frame_type = str(decoded["type"])
    seq = decoded.get("seq")
    if isinstance(seq, int) and not isinstance(seq, bool):
        return seq
    if frame_type in _SEQUENCED_TYPES or frame_type.startswith("orderbook_"):
        raise ValueError(f"kalshi {frame_type} frame missing integer 'seq'")
    return None


def _normalize_tickers(tickers: Sequence[str]) -> tuple[str, ...]:
    """Validate non-blank, non-empty tickers and deduplicate them while preserving order."""
    for ticker in tickers:
        if not isinstance(ticker, str) or not ticker or ticker != ticker.strip():
            raise ValueError("tickers must not contain blank or padded values")
    return tuple(dict.fromkeys(tickers))


def _normalize_kinds(kinds: Sequence[str]) -> tuple[str, ...]:
    """Validate requested socket kinds against :data:`CHANNELS` and deduplicate in order."""
    deduped = tuple(dict.fromkeys(kinds))
    if not deduped:
        raise ValueError("kinds must not be empty")
    for kind in deduped:
        if kind not in CHANNELS:
            raise ValueError(
                f"unknown kalshi socket kind {kind!r}; expected one of {tuple(CHANNELS)}"
            )
    return deduped


def _make_subscribe(channel: str, shard: tuple[str, ...] | None) -> Callable[[], tuple[str, ...]]:
    """Build a zero-arg subscribe callback returning one compact JSON subscribe frame.

    ``shard`` is ``None`` for a global channel (no ``market_tickers``).
    """
    params: dict[str, Any] = {"channels": [channel]}
    if shard is not None:
        params["market_tickers"] = list(shard)
    frame = json.dumps({"id": 1, "cmd": "subscribe", "params": params}, separators=(",", ":"))

    def _subscribe() -> tuple[str, ...]:
        return (frame,)

    return _subscribe


def kalshi_specs(
    tickers: Sequence[str],
    signer: HeaderSigner,
    *,
    kinds: Sequence[str] = DEFAULT_KINDS,
    max_tickers_per_socket: int = DEFAULT_MAX_TICKERS_PER_SOCKET,
    url: str = WS_URL,
) -> list[SocketSpec]:
    """Build one :class:`SocketSpec` per ``(kind, ticker shard)`` for Kalshi websocket recording.

    Each channel gets its own socket so per-``sid`` ``seq`` counters never share a connection.
    Handshake headers are requested fresh from ``signer`` on every connection attempt. No tickers gives no specs.
    """
    if max_tickers_per_socket <= 0:
        raise ValueError(f"max_tickers_per_socket must be positive, got {max_tickers_per_socket}")
    frozen_tickers = _normalize_tickers(tickers)
    frozen_kinds = _normalize_kinds(kinds)
    if not frozen_tickers:
        return []  # nothing to follow (offseason, between slates): the caller starts no Kalshi socket
    shards = [
        frozen_tickers[start : start + max_tickers_per_socket]
        for start in range(0, len(frozen_tickers), max_tickers_per_socket)
    ]

    specs: list[SocketSpec] = []
    for kind in frozen_kinds:
        kalshi_channel = CHANNELS[kind]
        # a global channel is one socket for all markets; the others get one socket per ticker shard
        plan: list[tuple[str, tuple[str, ...] | None]] = (
            [(f"{SOURCE}-{kind}", None)]
            if kind in GLOBAL_KINDS
            else [
                (f"{SOURCE}-{kind}" if len(shards) == 1 else f"{SOURCE}-{kind}-{index}", shard)
                for index, shard in enumerate(shards)
            ]
        )
        for name, shard_or_none in plan:
            specs.append(
                SocketSpec(
                    name=name,
                    source=SOURCE,
                    channel=kind,
                    url=url,
                    subscribe=_make_subscribe(kalshi_channel, shard_or_none),
                    allow_send=allow_kalshi_send,
                    headers=lambda: signer.headers("GET", WS_PATH),
                    protocol_ping=True,
                    text_ping=None,
                    silence_limit_s=None,
                    check=check_kalshi_frame,
                    sequence=kalshi_sequence,
                    resubscribe=None,
                )
            )
    return specs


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


def select_tickers(
    markets: Iterable[Mapping[str, Any]],
    *,
    now: datetime,
    horizon_hours: float = 30.0,
) -> list[str]:
    """Select ordered, deduplicated tickers for open/active Kalshi markets near ``now``."""
    if not _is_aware_datetime(now):
        raise ValueError("now must be timezone-aware")
    now_utc = now.astimezone(UTC)
    window_start = now_utc - timedelta(hours=MARKET_LOOKBACK_HOURS)
    window_end = now_utc + timedelta(hours=horizon_hours)
    selected: list[str] = []
    seen: set[str] = set()

    for market in markets:
        if not isinstance(market, Mapping):
            logger.debug("kalshi select_tickers: skipping non-mapping market")
            continue
        ticker = market.get("ticker")
        if not isinstance(ticker, str) or not ticker.strip():
            logger.debug("kalshi select_tickers: skipping market with missing/blank ticker")
            continue
        status = market.get("status")
        if not isinstance(status, str) or status not in _ACTIVE_STATUSES:
            continue
        when = _parse_timestamp(market.get("expected_expiration_time")) or _parse_timestamp(
            market.get("close_time")
        )
        if when is None:
            logger.debug(
                "kalshi select_tickers: market %r has missing or malformed timestamp",
                ticker,
            )
            continue
        if not (window_start <= when <= window_end):
            continue
        if ticker not in seen:
            seen.add(ticker)
            selected.append(ticker)
    return selected


async def fetch_open_markets(
    http: HttpClient,
    series_ticker: str,
    *,
    pages: int = DEFAULT_MARKET_PAGES,
) -> list[dict[str, Any]]:
    """Fetch up to ``pages`` cursor pages of open Kalshi markets for ``series_ticker``."""
    if not series_ticker.strip():
        raise ValueError("series_ticker must not be blank")
    if pages < 0:
        raise ValueError(f"pages must be non-negative, got {pages}")
    collected: list[dict[str, Any]] = []
    cursor = ""
    seen_cursors: set[str] = set()
    endpoint = BY_NAME["markets"]
    url = KALSHI_BASE + endpoint.path
    for _ in range(pages):
        params: dict[str, str] = {
            "series_ticker": series_ticker,
            "status": "open",
            "limit": str(endpoint.page_limit),
        }
        if cursor:
            params["cursor"] = cursor
        result = await http.get(url, params=params)
        payload = result.json()
        if not isinstance(payload, dict) or not isinstance(payload.get(endpoint.records), list):
            raise ValueError(f"kalshi {endpoint.path}: no {endpoint.records!r} list")
        batch = payload[endpoint.records]
        collected.extend(item for item in batch if isinstance(item, dict))
        cursor = str(payload.get("cursor") or "")
        if not cursor or not batch:
            break
        if cursor in seen_cursors:
            logger.warning(
                "kalshi %s repeated cursor %r after %d markets; stopping",
                endpoint.path,
                cursor,
                len(collected),
            )
            cursor = ""
            break
        seen_cursors.add(cursor)
    else:
        if cursor:
            logger.warning(
                "kalshi %s reached %d-page limit with cursor still returned (%d markets)",
                endpoint.path,
                pages,
                len(collected),
            )
    return collected


__all__ = [
    "CHANNELS",
    "DEFAULT_KINDS",
    "DEFAULT_MARKET_PAGES",
    "DEFAULT_MAX_TICKERS_PER_SOCKET",
    "GLOBAL_KINDS",
    "MARKET_LOOKBACK_HOURS",
    "SOURCE",
    "WS_PATH",
    "WS_URL",
    "HeaderSigner",
    "allow_kalshi_send",
    "check_kalshi_frame",
    "fetch_open_markets",
    "kalshi_sequence",
    "kalshi_specs",
    "select_tickers",
]
