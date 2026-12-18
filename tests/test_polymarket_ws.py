"""Tests for Polymarket websocket specs, validators, planner, and recorder wiring (task 4.2)."""

import asyncio
import contextlib
import json
import logging
import threading
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from itertools import repeat
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from websockets.asyncio.server import ServerConnection, serve

from baseballpy.core.config import (
    MARKET_WS_DIRNAME,
    POLYMARKET_CLOB_HOST,
    POLYMARKET_GAMMA_HOST,
    LakeConfig,
    QuarantineConfig,
    RateLimitConfig,
)
from baseballpy.core.http import HttpClient
from baseballpy.core.marketjournal import MarketRecord, read_market_journal
from baseballpy.core.quarantine import Quarantine
from baseballpy.core.recorder import Recorder, SocketSpec, SocketStats
from baseballpy.sources.polymarket.ws import (
    DEFAULT_EVENT_PAGES,
    MARKET_URL,
    MAX_TOKENS_PER_SOCKET,
    SOURCE,
    SPORTS_URL,
    allow_market_send,
    check_market_frame,
    check_sports_frame,
    fetch_open_events,
    market_spec,
    market_specs,
    select_tokens,
    sports_spec,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "market_ws"


class _FakeClock:
    """Thread-safe counting microsecond clock for tests (satisfies ``ClockLike``)."""

    def __init__(self, start_us: int = 1_700_000_000_000_000, step_us: int = 1) -> None:
        self._next_us = start_us
        self._step_us = step_us
        self._lock = threading.Lock()

    def now_us(self) -> int:
        with self._lock:
            value = self._next_us
            self._next_us += self._step_us
            return value


@contextlib.asynccontextmanager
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
) -> tuple[LakeConfig, Quarantine, Recorder]:
    lake = LakeConfig(home=tmp_path)
    quarantine = Quarantine(QuarantineConfig(base_dir=tmp_path))
    recorder = Recorder(
        lake,
        specs,
        clock=_FakeClock(),
        quarantine=quarantine,
        delays=_fast_delays,
        flush_interval_s=0.02,
    )
    return lake, quarantine, recorder


@pytest.fixture
def http() -> Iterator[HttpClient]:
    rates = RateLimitConfig(
        host_rates={
            POLYMARKET_CLOB_HOST: 1000.0,
            POLYMARKET_GAMMA_HOST: 1000.0,
        },
        default_requests_per_second=1000.0,
        backoff_factor=0.001,
        max_retries=2,
    )
    client = HttpClient(rates, http2=False)
    yield client
    client.close()


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        ("PING", True),
        ('{"assets_ids":["T1","T2"],"type":"market"}', True),
        ('{"assets_ids":["T1"],"operation":"subscribe"}', True),
        ('{"assets_ids":["T1"],"operation":"unsubscribe"}', True),
        ('{"assets_ids":["T1"],"type":"market","custom_feature_enabled":true}', True),
        ('{"assets_ids":[],"type":"market"}', False),
        ('{"assets_ids":[""],"type":"market"}', False),
        ('{"assets_ids":["   "],"type":"market"}', False),
        ('{"assets_ids":["T1"," "],"type":"market"}', False),
        ('{"assets_ids":["T1"],"type":"market","operation":"subscribe"}', False),
        ('{"assets_ids":["T1"],"type":"market","operation":"unsubscribe"}', False),
        ("pong", False),
        ("PONG", False),
        ("", False),
        ("not json", False),
        ('{"type":"order"}', False),
        ('{"assets_ids":["T1"],"type":"order"}', False),
        ('{"assets_ids":["T1"],"type":"market","extra":1}', False),
        ('{"assets_ids":["T1"],"type":"market","custom_feature_enabled":"yes"}', False),
        ('{"assets_ids":["T1"],"operation":"order"}', False),
        ('{"assets_ids":["T1"],"type":"order","operation":"subscribe"}', False),
        ('{"assets_ids":"T1","type":"market"}', False),
        ('{"assets_ids":[123],"type":"market"}', False),
        ('{"assets_ids":[{"nested":1}],"type":"market"}', False),
        ('{"type":"market"}', False),
        ('{"assets_ids":["T1"]}', False),
        ('["PING"]', False),
        ('"PING"', False),
    ],
)
def test_allow_market_send_truth_table(frame: str, expected: bool) -> None:
    assert allow_market_send(frame) is expected


def test_market_specs_shards_and_market_spec_validates_limits_and_dedupes(
    http: HttpClient,
) -> None:
    assert MAX_TOKENS_PER_SOCKET == 500
    ids = [f"id-{i}" for i in range(1200)]
    specs = market_specs(ids, http)
    assert [s.name for s in specs] == [
        "polymarket-market-0",
        "polymarket-market-1",
        "polymarket-market-2",
    ]
    assert [list(s.subscribe()) for s in specs] == [
        [
            f'{{"assets_ids":{json.dumps(ids[:500], separators=(",", ":"))},"type":"market","custom_feature_enabled":true}}'
        ],
        [
            f'{{"assets_ids":{json.dumps(ids[500:1000], separators=(",", ":"))},"type":"market","custom_feature_enabled":true}}'
        ],
        [
            f'{{"assets_ids":{json.dumps(ids[1000:], separators=(",", ":"))},"type":"market","custom_feature_enabled":true}}'
        ],
    ]
    assert all(s.allow_send(frame) for s in specs for frame in s.subscribe())

    single = market_specs(["T1", "T2", "T1"], http)
    assert len(single) == 1
    assert single[0].name == "polymarket-market"
    assert list(single[0].subscribe()) == [
        '{"assets_ids":["T1","T2"],"type":"market","custom_feature_enabled":true}'
    ]

    assert market_specs([], http) == []

    chunked = market_spec(["A", "B", "C", "D", "E", "B"], http, max_per_frame=2)
    assert list(chunked.subscribe()) == [
        '{"assets_ids":["A","B"],"type":"market","custom_feature_enabled":true}',
        '{"assets_ids":["C","D"],"operation":"subscribe","custom_feature_enabled":true}',
        '{"assets_ids":["E"],"operation":"subscribe","custom_feature_enabled":true}',
    ]
    assert all(chunked.allow_send(frame) for frame in chunked.subscribe())

    deduped = market_spec(["T1"] * 501, http)
    assert list(deduped.subscribe()) == [
        '{"assets_ids":["T1"],"type":"market","custom_feature_enabled":true}'
    ]

    with pytest.raises(ValueError, match="empty"):
        market_spec([], http)

    with pytest.raises(ValueError, match="500"):
        market_spec([f"id-{i}" for i in range(501)], http)

    with pytest.raises(ValueError, match="blank"):
        market_spec(["T1", "  "], http)

    with pytest.raises(ValueError, match="blank"):
        market_specs(["T1", ""], http)

    with pytest.raises(ValueError, match="max_per_frame"):
        market_spec(["T1"], http, max_per_frame=0)

    with pytest.raises(ValueError, match="max_per_frame"):
        market_spec(["T1"], http, max_per_frame=MAX_TOKENS_PER_SOCKET + 1)

    with pytest.raises(ValueError, match="max_per_socket"):
        market_specs(["T1"], http, max_per_socket=MAX_TOKENS_PER_SOCKET + 1)


def test_frame_validators_accept_fixtures_and_reject_bad_payloads() -> None:
    market_lines = [
        line for line in (_FIXTURES / "polymarket_market.jsonl").read_bytes().splitlines() if line
    ]
    assert len(market_lines) >= 6
    for line in market_lines:
        check_market_frame(line)

    sports_lines = [
        line for line in (_FIXTURES / "polymarket_sports.jsonl").read_bytes().splitlines() if line
    ]
    assert len(sports_lines) >= 6
    for line in sports_lines:
        check_sports_frame(line)

    check_market_frame(b"PONG")

    for bad in (b"not json", b"", b"123", b'"text"', b"[1, 2]", b'["bad"]', b'[{"a":1},"bad"]'):
        with pytest.raises(ValueError):
            check_market_frame(bad)

    for bad_sports in (b"123", b'"text"', b"[]", b"not json", b""):
        with pytest.raises(ValueError):
            check_sports_frame(bad_sports)


def test_market_and_sports_specs_expose_expected_configuration(http: HttpClient) -> None:
    assert SOURCE == "polymarket"
    m_spec = market_spec(["T1"], http)
    assert m_spec.name == "polymarket-market"
    assert m_spec.source == "polymarket"
    assert m_spec.channel == "market"
    assert m_spec.url == MARKET_URL == "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    assert m_spec.protocol_ping is False
    assert m_spec.text_ping == "PING"
    assert m_spec.text_ping_interval_s == 10.0
    assert m_spec.silence_limit_s == 30.0
    assert m_spec.allow_send is allow_market_send
    assert m_spec.check is check_market_frame
    assert m_spec.snapshot is not None

    s_spec = sports_spec()
    assert s_spec.name == "polymarket-sports"
    assert s_spec.source == "polymarket"
    assert s_spec.channel == "sports"
    assert s_spec.url == SPORTS_URL == "wss://sports-api.polymarket.com/ws"
    assert s_spec.protocol_ping is True
    assert s_spec.text_ping is None
    assert s_spec.silence_limit_s is None
    assert list(s_spec.subscribe()) == []
    assert s_spec.allow_send("PING") is False
    assert s_spec.allow_send('{"assets_ids":["T1"],"type":"market"}') is False
    assert s_spec.check is check_sports_frame
    assert s_spec.snapshot is None


@respx.mock
@pytest.mark.asyncio
async def test_snapshot_skips_failing_and_invalid_tokens_preserves_order_and_caps_concurrency(
    http: HttpClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret_body = "INTERNAL_SERVER_TRACEBACK_DO_NOT_LOG"  # noqa: S105
    bodies_by_id = {
        "T1": b'{"asset_id":"T1","bids":[],"asks":[]}',
        "T5": b'{"asset_id":"T5","bids":[],"asks":[]}',
    }
    calls_by_token: Counter[str] = Counter()

    def part1_handler(request: httpx.Request) -> httpx.Response:
        tok = request.url.params.get("token_id", "")
        calls_by_token[tok] += 1
        if tok == "T2":
            return httpx.Response(500, text=secret_body)
        if tok == "T3":
            return httpx.Response(200, content=f"<html>{secret_body}</html>".encode())
        if tok == "T4":
            return httpx.Response(200, content=b"[1, 2]")
        return httpx.Response(200, content=bodies_by_id[tok])

    route = respx.get("https://clob.polymarket.com/book").mock(side_effect=part1_handler)
    spec = market_spec(["T1", "T2", "T3", "T4", "T5"], http)
    assert spec.snapshot is not None

    with caplog.at_level(logging.WARNING, logger="baseballpy.sources.polymarket.ws"):
        async with asyncio.timeout(10):
            snapshots = list(await spec.snapshot())

    assert snapshots == [bodies_by_id["T1"], bodies_by_id["T5"]]
    assert dict(calls_by_token) == {"T1": 1, "T2": 2, "T3": 1, "T4": 1, "T5": 1}
    assert route.call_count == 6
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 3
    assert any("HttpStatusError" in w.message and "T2" in w.message for w in warnings)
    assert any("DecodeError" in w.message and "T3" in w.message for w in warnings)
    assert any("list" in w.message and "T4" in w.message for w in warnings)
    assert secret_body not in caplog.text

    in_flight = 0
    max_in_flight = 0

    async def concurrency_handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        if in_flight > max_in_flight:
            max_in_flight = in_flight
        try:
            await asyncio.sleep(0.02)
            tok = request.url.params.get("token_id", "")
            return httpx.Response(200, content=f'{{"asset_id":"{tok}"}}'.encode())
        finally:
            in_flight -= 1

    respx.get("https://clob.polymarket.com/book").mock(side_effect=concurrency_handler)
    many_ids = [f"TOK-{i:02d}" for i in range(20)]
    many_spec = market_spec(many_ids, http)
    assert many_spec.snapshot is not None
    async with asyncio.timeout(10):
        many_snapshots = list(await many_spec.snapshot())

    assert many_snapshots == [f'{{"asset_id":"{tok}"}}'.encode() for tok in many_ids]
    assert 1 < max_in_flight <= 8


@respx.mock
@pytest.mark.asyncio
async def test_snapshot_logs_warning_and_returns_empty_when_all_tokens_fail(
    http: HttpClient, caplog: pytest.LogCaptureFixture
) -> None:
    calls_by_token: Counter[str] = Counter()

    def failing_handler(request: httpx.Request) -> httpx.Response:
        tok = request.url.params.get("token_id", "")
        calls_by_token[tok] += 1
        return httpx.Response(502, text="bad gateway")

    respx.get("https://clob.polymarket.com/book").mock(side_effect=failing_handler)
    spec = market_spec(["T1", "T2"], http)
    assert spec.snapshot is not None

    with caplog.at_level(logging.WARNING, logger="baseballpy.sources.polymarket.ws"):
        async with asyncio.timeout(10):
            snapshots = list(await spec.snapshot())

    assert snapshots == []
    assert dict(calls_by_token) == {"T1": 2, "T2": 2}
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert any("all book snapshots failed" in msg for msg in warnings)


def test_select_tokens_filters_deduplicates_and_skips_malformed() -> None:
    now = datetime(2026, 6, 15, 18, 0, 0, tzinfo=UTC)
    events: list[dict[str, Any]] = [
        {
            "id": "e-open",
            "closed": False,
            "markets": [
                {
                    "id": "m-in-window",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["A1", "A2"]',
                    "gameStartTime": (now + timedelta(hours=2)).isoformat(),
                    "endDate": (now + timedelta(days=5)).isoformat(),
                },
                {
                    "id": "m-inactive",
                    "closed": False,
                    "active": False,
                    "clobTokenIds": '["SKIP_INACTIVE"]',
                    "gameStartTime": (now + timedelta(hours=2)).isoformat(),
                },
                {
                    "id": "m-closed",
                    "closed": True,
                    "active": True,
                    "clobTokenIds": '["SKIP_CLOSED"]',
                    "gameStartTime": (now + timedelta(hours=2)).isoformat(),
                },
                {
                    "id": "m-too-far",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["SKIP_FUTURE"]',
                    "gameStartTime": (now + timedelta(days=3)).isoformat(),
                },
                {
                    "id": "m-too-old",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["SKIP_OLD"]',
                    "gameStartTime": (now - timedelta(hours=20)).isoformat(),
                },
                {
                    "id": "m-enddate-fallback",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": ["B1", "B2"],
                    "endDate": (now + timedelta(hours=5)).isoformat(),
                },
                {
                    "id": "m-bad-tokens",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": "{not-a-json-list",
                    "gameStartTime": (now + timedelta(hours=1)).isoformat(),
                },
                {
                    "id": "m-dup",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["A2", "C1"]',
                    "gameStartTime": (now - timedelta(hours=11)).isoformat(),
                },
            ],
        },
        {
            "id": "e-closed",
            "closed": True,
            "markets": [
                {
                    "id": "m-under-closed-event",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["SKIP_EVENT_CLOSED"]',
                    "gameStartTime": (now + timedelta(hours=1)).isoformat(),
                }
            ],
        },
    ]

    assert select_tokens(events, now=now) == ["A1", "A2", "B1", "B2", "C1"]


def test_select_tokens_edge_cases_timezones_boundaries_and_flags() -> None:
    now_utc = datetime(2026, 6, 15, 18, 0, 0, tzinfo=UTC)
    edt = timezone(timedelta(hours=-4))
    now_edt = now_utc.astimezone(edt)

    with pytest.raises(ValueError, match="timezone-aware"):
        select_tokens([], now=datetime(2026, 6, 15, 18, 0, 0))  # noqa: DTZ001

    events: list[dict[str, Any]] = [
        {
            "id": "e-edges",
            "closed": False,
            "active": True,
            "archived": False,
            "ended": False,
            "markets": [
                {
                    "id": "m-start-edge",
                    "closed": False,
                    "active": True,
                    "enableOrderBook": True,
                    "clobTokenIds": '["EDGE_START"]',
                    "gameStartTime": "2026-06-15T06:00:00Z",
                },
                {
                    "id": "m-before-start-edge",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["OUT_OLD"]',
                    "gameStartTime": "2026-06-15T05:59:59Z",
                },
                {
                    "id": "m-end-edge",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["EDGE_END"]',
                    "gameStartTime": "2026-06-17T00:00:00Z",
                },
                {
                    "id": "m-after-end-edge",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["OUT_FUTURE"]',
                    "gameStartTime": "2026-06-17T00:00:01Z",
                },
                {
                    "id": "m-offset-fallback",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["OFFSET_FALLBACK"]',
                    "gameStartTime": "TBD",
                    "endDate": "2026-06-15T14:00:00-04:00",
                },
                {
                    "id": "m-no-clob",
                    "closed": False,
                    "active": True,
                    "enableOrderBook": False,
                    "clobTokenIds": '["SKIP_NO_BOOK"]',
                    "gameStartTime": "2026-06-15T19:00:00Z",
                },
                {
                    "id": "m-archived",
                    "closed": False,
                    "active": True,
                    "archived": True,
                    "clobTokenIds": '["SKIP_M_ARCHIVED"]',
                    "gameStartTime": "2026-06-15T19:00:00Z",
                },
                {
                    "id": "m-blank-token",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["   ", "SKIP_BLANK"]',
                    "gameStartTime": "2026-06-15T19:00:00Z",
                },
            ],
        },
        {
            "id": "e-inactive",
            "closed": False,
            "active": False,
            "markets": [
                {
                    "id": "m-e-inactive",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["SKIP_E_INACTIVE"]',
                    "gameStartTime": "2026-06-15T19:00:00Z",
                }
            ],
        },
        {
            "id": "e-archived",
            "closed": False,
            "archived": True,
            "markets": [
                {
                    "id": "m-e-archived",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["SKIP_E_ARCHIVED"]',
                    "gameStartTime": "2026-06-15T19:00:00Z",
                }
            ],
        },
        {
            "id": "e-ended",
            "closed": False,
            "ended": True,
            "markets": [
                {
                    "id": "m-e-ended",
                    "closed": False,
                    "active": True,
                    "clobTokenIds": '["SKIP_E_ENDED"]',
                    "gameStartTime": "2026-06-15T19:00:00Z",
                }
            ],
        },
    ]

    assert select_tokens(events, now=now_edt) == [
        "EDGE_START",
        "EDGE_END",
        "OFFSET_FALLBACK",
    ]
    assert select_tokens(events, now=now_utc, horizon_hours=6.0) == [
        "EDGE_START",
        "OFFSET_FALLBACK",
    ]


@respx.mock
@pytest.mark.asyncio
async def test_fetch_open_events_follows_keyset_cursor_defaults_to_ten_and_warns_on_truncation(
    http: HttpClient, caplog: pytest.LogCaptureFixture
) -> None:
    assert DEFAULT_EVENT_PAGES == 10
    seen_params: list[dict[str, str]] = []

    def paginated_handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen_params.append(params)
        cursor = params.get("after_cursor", "")
        if not cursor:
            return httpx.Response(200, json={"events": [{"id": "e1"}], "next_cursor": "c2"})
        if cursor == "c2":
            return httpx.Response(200, json={"events": [{"id": "e2"}], "next_cursor": "c3"})
        if cursor == "c3":
            return httpx.Response(200, json={"events": [{"id": "e3"}], "next_cursor": "c4"})
        return httpx.Response(200, json={"events": [{"id": "e4"}], "next_cursor": None})

    respx.get("https://gamma-api.polymarket.com/events/keyset").mock(side_effect=paginated_handler)
    with caplog.at_level(logging.WARNING, logger="baseballpy.sources.polymarket.ws"):
        async with asyncio.timeout(10):
            all_events = await fetch_open_events(http, 100381)

    assert all_events == [{"id": "e1"}, {"id": "e2"}, {"id": "e3"}, {"id": "e4"}]
    assert len(seen_params) == 4
    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []

    seen_params.clear()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="baseballpy.sources.polymarket.ws"):
        async with asyncio.timeout(10):
            truncated_events = await fetch_open_events(http, 100381, pages=2)

    assert truncated_events == [{"id": "e1"}, {"id": "e2"}]
    assert seen_params == [
        {"tag_id": "100381", "closed": "false", "limit": "100"},
        {"tag_id": "100381", "closed": "false", "limit": "100", "after_cursor": "c2"},
    ]
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "cursor" in warnings[0]


@pytest.mark.asyncio
async def test_market_spec_runs_end_to_end_with_recorder(tmp_path: Path, http: HttpClient) -> None:
    fixture_lines = [
        line.decode("utf-8")
        for line in (_FIXTURES / "polymarket_market.jsonl").read_bytes().splitlines()
        if line
    ]
    sample_frames = fixture_lines[:2]
    expected_sub = '{"assets_ids":["T1","T2"],"type":"market","custom_feature_enabled":true}'
    received_sub: list[str] = []

    async def handler(connection: ServerConnection) -> None:
        sub = str(await connection.recv())
        received_sub.append(sub)
        assert sub == expected_sub
        for frame in sample_frames:
            await connection.send(frame)
        async for msg in connection:
            if msg == "PING":
                await connection.send("PONG")

    async with _ws_server(handler) as url:
        spec = market_spec(
            ["T1", "T2"],
            http,
            url=url,
            text_ping_interval_s=0.1,
            silence_limit_s=2.0,
        )
        lake, quarantine, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task: asyncio.Task[dict[str, SocketStats]] = asyncio.create_task(recorder.run(stop))
        expected_recv = {
            sample_frames[0].encode("utf-8"),
            sample_frames[1].encode("utf-8"),
            b"PONG",
        }
        try:
            async with asyncio.timeout(10):
                while True:
                    journals = _read_journals(lake, "polymarket")
                    if journals:
                        recs = journals[0][2]
                        sent = {
                            r.payload for r in recs if r.kind == "message" and r.direction == "send"
                        }
                        recvd = {
                            r.payload for r in recs if r.kind == "message" and r.direction == "recv"
                        }
                        if b"PING" in sent and expected_recv <= recvd:
                            break
                    await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert received_sub == [expected_sub]
    assert stats[spec.name].connections == 1
    assert stats[spec.name].quarantined == 0
    assert stats[spec.name].gaps == 0
    assert list(quarantine.config.quarantine_dir.rglob("*.jsonl")) == []

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    _, _, records = journals[0]
    sent_payloads = [r.payload for r in records if r.kind == "message" and r.direction == "send"]
    recv_payloads = [r.payload for r in records if r.kind == "message" and r.direction == "recv"]
    assert sent_payloads[0] == expected_sub.encode("utf-8")
    assert b"PING" in sent_payloads
    assert sample_frames[0].encode("utf-8") in recv_payloads
    assert sample_frames[1].encode("utf-8") in recv_payloads
    assert b"PONG" in recv_payloads


@respx.mock
@pytest.mark.asyncio
async def test_market_spec_takes_rest_snapshots_only_on_reconnect(
    tmp_path: Path, http: HttpClient
) -> None:
    fixture_lines = [
        line.decode("utf-8")
        for line in (_FIXTURES / "polymarket_market.jsonl").read_bytes().splitlines()
        if line
    ]
    frame_one, frame_two = fixture_lines[0], fixture_lines[1]
    snap_bodies = {
        "T1": b'{"asset_id":"T1","bids":[],"asks":[]}',
        "T2": b'{"asset_id":"T2","bids":[],"asks":[]}',
    }
    snap_route = respx.get("https://clob.polymarket.com/book").mock(
        side_effect=lambda req: httpx.Response(
            200, content=snap_bodies[req.url.params.get("token_id", "")]
        )
    )

    conn_count = 0

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        await connection.recv()
        if idx == 1:
            await connection.send(frame_one)
            await connection.close()
        else:
            await connection.send(frame_two)
            async for msg in connection:
                if msg == "PING":
                    await connection.send("PONG")

    async with _ws_server(handler) as url:
        spec = market_spec(
            ["T1", "T2"],
            http,
            url=url,
            text_ping_interval_s=0.1,
            silence_limit_s=2.0,
        )
        lake, quarantine, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task: asyncio.Task[dict[str, SocketStats]] = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                while True:
                    journals = _read_journals(lake, "polymarket")
                    if len(journals) >= 2:
                        recvd = {
                            r.payload
                            for r in journals[1][2]
                            if r.kind == "message" and r.direction == "recv"
                        }
                        snaps_done = [r for r in journals[1][2] if r.channel == "snapshot"]
                        # the snapshots run beside the live feed; wait for both, or the test is a race
                        if frame_two.encode("utf-8") in recvd and len(snaps_done) >= 2:
                            break
                    await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections == 2
    assert stats[spec.name].gaps == 1
    assert stats[spec.name].quarantined == 0
    assert snap_route.call_count == 2
    assert list(quarantine.config.quarantine_dir.rglob("*.jsonl")) == []

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 2
    _, _, conn1_records = journals[0]
    _, _, conn2_records = journals[1]
    assert [r for r in conn1_records if r.channel == "snapshot"] == []
    conn2_snaps = [r for r in conn2_records if r.channel == "snapshot"]
    assert [r.payload for r in conn2_snaps] == [snap_bodies["T1"], snap_bodies["T2"]]
    assert all(r.kind == "message" and r.direction == "recv" for r in conn2_snaps)


@pytest.mark.asyncio
async def test_sports_spec_runs_end_to_end_with_recorder_without_sending(tmp_path: Path) -> None:
    sports_lines = [
        line for line in (_FIXTURES / "polymarket_sports.jsonl").read_bytes().splitlines() if line
    ]
    assert len(sports_lines) >= 6
    client_frames: list[str | bytes] = []

    async def handler(connection: ServerConnection) -> None:
        async def _drain() -> None:
            async for msg in connection:
                client_frames.append(msg)

        drain_task = asyncio.create_task(_drain())
        try:
            for line in sports_lines:
                await connection.send(line.decode("utf-8"))
            await connection.wait_closed()
        finally:
            drain_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await drain_task

    async with _ws_server(handler) as url:
        spec = sports_spec(url=url)
        lake, quarantine, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task: asyncio.Task[dict[str, SocketStats]] = asyncio.create_task(recorder.run(stop))
        expected = set(sports_lines)
        try:
            async with asyncio.timeout(10):
                while True:
                    journals = _read_journals(lake, "polymarket")
                    if journals:
                        recvd = {
                            r.payload
                            for r in journals[0][2]
                            if r.kind == "message" and r.direction == "recv"
                        }
                        if expected <= recvd:
                            break
                    await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert client_frames == []
    assert stats[spec.name].connections == 1
    assert stats[spec.name].messages == len(sports_lines)
    assert stats[spec.name].quarantined == 0
    assert list(quarantine.config.quarantine_dir.rglob("*.jsonl")) == []

    journals = _read_journals(lake, "polymarket")
    assert len(journals) == 1
    _, _, records = journals[0]
    assert [r for r in records if r.direction == "send"] == []
    recv_records = [r for r in records if r.kind == "message" and r.direction == "recv"]
    assert [r.payload for r in recv_records] == sports_lines
    assert all(r.channel == "sports" for r in recv_records)


@respx.mock
@pytest.mark.asyncio
async def test_market_spec_reconnects_on_silence_when_pong_is_withheld(
    tmp_path: Path, http: HttpClient
) -> None:
    sample_frame = next(
        line for line in (_FIXTURES / "polymarket_market.jsonl").read_bytes().splitlines() if line
    )
    respx.get("https://clob.polymarket.com/book").mock(
        return_value=httpx.Response(200, content=b'{"asset_id":"T1","bids":[],"asks":[]}')
    )
    conn_count = 0

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        await connection.recv()
        if idx == 1:
            async for _ in connection:
                pass
        else:
            await connection.send(sample_frame.decode("utf-8"))
            async for msg in connection:
                if msg == "PING":
                    await connection.send("PONG")

    async with _ws_server(handler) as url:
        spec = market_spec(
            ["T1"],
            http,
            url=url,
            text_ping_interval_s=0.1,
            silence_limit_s=0.4,
        )
        lake, quarantine, recorder = _make_recorder(tmp_path, [spec])
        stop = asyncio.Event()
        task: asyncio.Task[dict[str, SocketStats]] = asyncio.create_task(recorder.run(stop))
        try:
            async with asyncio.timeout(10):
                while True:
                    journals = _read_journals(lake, "polymarket")
                    if len(journals) >= 2:
                        recvd = {
                            r.payload
                            for r in journals[1][2]
                            if r.kind == "message" and r.direction == "recv"
                        }
                        if sample_frame in recvd:
                            break
                    await asyncio.sleep(0.02)
                stop.set()
                stats = await task
        finally:
            if not task.done():
                task.cancel()

    assert stats[spec.name].connections >= 2
    assert stats[spec.name].gaps >= 1
    assert stats[spec.name].quarantined == 0
    assert list(quarantine.config.quarantine_dir.rglob("*.jsonl")) == []

    journals = _read_journals(lake, "polymarket")
    assert len(journals) >= 2
    conn2_gaps = [r for r in journals[1][2] if r.kind == "gap"]
    assert len(conn2_gaps) == 1
    assert json.loads(conn2_gaps[0].payload.decode("utf-8"))["reason"] == "silence"
