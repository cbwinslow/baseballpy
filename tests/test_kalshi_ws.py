"""Tests for Kalshi websocket specs, allowlist, validators, planner, and recorder wiring (task 4.3)."""

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from itertools import repeat
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from websockets.asyncio.server import ServerConnection, serve

from baseballpy.core.audit import AuditLogger
from baseballpy.core.config import (
    KALSHI_HOST,
    MARKET_WS_DIRNAME,
    AuditConfig,
    LakeConfig,
    QuarantineConfig,
    RateLimitConfig,
)
from baseballpy.core.http import HttpClient
from baseballpy.core.marketjournal import MarketRecord, read_market_journal
from baseballpy.core.quarantine import Quarantine
from baseballpy.core.recorder import Recorder, SocketSpec, SocketStats
from baseballpy.sources.kalshi.ws import (
    CHANNELS,
    DEFAULT_MARKET_PAGES,
    DEFAULT_MAX_TICKERS_PER_SOCKET,
    SOURCE,
    WS_PATH,
    WS_URL,
    allow_kalshi_send,
    check_kalshi_frame,
    fetch_open_markets,
    kalshi_sequence,
    kalshi_specs,
    select_tickers,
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


class _FakeSigner:
    """Fake ``HeaderSigner`` counting calls and emitting distinct fake headers per call."""

    def __init__(self, access_id: str, sig_prefix: str) -> None:
        self._access_id = access_id
        self._sig_prefix = sig_prefix
        self.calls: list[tuple[str, str]] = []

    def headers(self, method: str, url: str) -> dict[str, str]:
        self.calls.append((method, url))
        idx = len(self.calls)
        return {
            "KALSHI-ACCESS-KEY": self._access_id,
            "KALSHI-ACCESS-TIMESTAMP": str(1_700_000_000_000 + idx),
            "KALSHI-ACCESS-SIGNATURE": f"{self._sig_prefix}-{idx}",
        }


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
    *,
    audit: AuditLogger | None = None,
) -> tuple[LakeConfig, Quarantine, Recorder]:
    lake = LakeConfig(home=tmp_path)
    quarantine = Quarantine(QuarantineConfig(base_dir=tmp_path))
    recorder = Recorder(
        lake,
        specs,
        clock=_FakeClock(),
        quarantine=quarantine,
        audit=audit,
        delays=_fast_delays,
        flush_interval_s=0.02,
    )
    return lake, quarantine, recorder


@pytest.fixture
def http() -> Iterator[HttpClient]:
    rates = RateLimitConfig(
        host_rates={KALSHI_HOST: 1000.0},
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
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":["T1"]}}',
            True,
        ),
        (
            '{"id":2,"cmd":"subscribe","params":{"channels":["trade","orderbook_delta"],"market_tickers":["T1","T2"]}}',
            True,
        ),
        ('{"id":3,"cmd":"list_subscriptions"}', True),
        ('{"id":4,"cmd":"list_subscriptions","params":{}}', True),
        ('{"id":5,"cmd":"unsubscribe","params":{"sids":[1,2]}}', True),
        (
            '{"id":6,"cmd":"update_subscription","params":{"sids":[1],"market_tickers":["T2"],"action":"add_markets"}}',
            True,
        ),
        ('{"id":7,"cmd":"update_subscription","params":{"sids":[1]}}', True),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["fill"],"market_tickers":["T1"]}}',
            False,
        ),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["order_group_updates"],"market_tickers":["T1"]}}',
            False,
        ),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["communications"],"market_tickers":["T1"]}}',
            False,
        ),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker","fill"],"market_tickers":["T1"]}}',
            False,
        ),
        ('{"id":1,"cmd":"subscribe","params":{"channels":[],"market_tickers":["T1"]}}', False),
        ('{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":[]}}', False),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":[""]}}',
            False,
        ),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":["T1","   "]}}',
            False,
        ),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":["T1"],"extra":1}}',
            False,
        ),
        ('{"id":1,"cmd":"subscribe","params":{"channels":["ticker"]}}', False),
        ('{"id":1,"cmd":"subscribe"}', False),
        (
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":["T1"]},"extra":1}',
            False,
        ),
        (
            '{"id":"1","cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":["T1"]}}',
            False,
        ),
        ('{"id":true,"cmd":"list_subscriptions"}', False),
        ('{"id":1.5,"cmd":"list_subscriptions"}', False),
        ('{"cmd":"list_subscriptions"}', False),
        ('{"id":1,"cmd":"list_subscriptions","params":{"extra":1}}', False),
        ('{"id":1,"cmd":"list_subscriptions","params":null}', False),
        ('{"id":1,"cmd":"unsubscribe","params":{"sids":[]}}', False),
        ('{"id":1,"cmd":"unsubscribe","params":{"sids":["1"]}}', False),
        ('{"id":1,"cmd":"unsubscribe","params":{"sids":[true]}}', False),
        ('{"id":1,"cmd":"unsubscribe","params":{"sids":[1],"extra":1}}', False),
        ('{"id":1,"cmd":"update_subscription","params":{}}', False),
        ('{"id":1,"cmd":"update_subscription","params":{"sids":[1],"extra":1}}', False),
        ('{"id":1,"cmd":"update_subscription","params":{"market_tickers":[""]}}', False),
        ('{"id":1,"cmd":"update_subscription","params":{"action":""}}', False),
        ('{"id":1,"cmd":"order","params":{}}', False),
        ('{"id":1,"cmd":"unknown"}', False),
        ("", False),
        ("not json", False),
        ("[]", False),
        ('"subscribe"', False),
    ],
)
def test_allow_kalshi_send_truth_table(frame: str, expected: bool) -> None:
    assert allow_kalshi_send(frame) is expected


def test_kalshi_specs_build_shards_validate_and_call_signer_fresh() -> None:
    assert SOURCE == "kalshi"
    assert WS_PATH == "/trade-api/ws/v2"
    assert WS_URL == "wss://api.elections.kalshi.com/trade-api/ws/v2"
    assert CHANNELS == {
        "ticker": "ticker",
        "trade": "trade",
        "book": "orderbook_delta",
        "lifecycle": "market_lifecycle_v2",
    }
    assert DEFAULT_MAX_TICKERS_PER_SOCKET == 100

    signer = _FakeSigner("FAKEKEY-1", "FAKESIG")
    specs = kalshi_specs(["T1", "T2", "T1"], signer)
    assert [s.name for s in specs] == [
        "kalshi-ticker",
        "kalshi-trade",
        "kalshi-book",
        "kalshi-lifecycle",
    ]
    assert [s.channel for s in specs] == ["ticker", "trade", "book", "lifecycle"]
    assert all(s.source == "kalshi" for s in specs)
    assert all(s.url == WS_URL for s in specs)
    assert [list(s.subscribe()) for s in specs] == [
        [
            '{"id":1,"cmd":"subscribe","params":{"channels":["ticker"],"market_tickers":["T1","T2"]}}'
        ],
        ['{"id":1,"cmd":"subscribe","params":{"channels":["trade"],"market_tickers":["T1","T2"]}}'],
        [
            '{"id":1,"cmd":"subscribe","params":{"channels":["orderbook_delta"],"market_tickers":["T1","T2"]}}'
        ],
        # a global channel: every market, no ticker list (official spec: a ticker filter is not supported)
        ['{"id":1,"cmd":"subscribe","params":{"channels":["market_lifecycle_v2"]}}'],
    ]
    assert all(s.allow_send(frame) for s in specs for frame in s.subscribe())

    for spec in specs:
        assert spec.protocol_ping is True
        assert spec.text_ping is None
        assert spec.silence_limit_s is None
        assert spec.resubscribe is None
        assert spec.snapshot is None
        assert spec.allow_send is allow_kalshi_send
        assert spec.check is check_kalshi_frame
        assert spec.sequence is kalshi_sequence
        assert spec.headers is not None

    # Constructing specs did not call the signer; each headers() call signs fresh.
    assert signer.calls == []
    h1 = specs[0].headers()
    h2 = specs[0].headers()
    assert signer.calls == [("GET", WS_PATH), ("GET", WS_PATH)]
    assert h1 != h2
    assert h1["KALSHI-ACCESS-KEY"] == "FAKEKEY-1"
    assert h1["KALSHI-ACCESS-SIGNATURE"] == "FAKESIG-1"
    assert h2["KALSHI-ACCESS-SIGNATURE"] == "FAKESIG-2"

    many_tickers = [f"KXMLB-{i:03d}" for i in range(250)]
    sharded = kalshi_specs(many_tickers, signer, max_tickers_per_socket=100)
    assert len(sharded) == 10
    assert [s.name for s in sharded] == [
        "kalshi-ticker-0",
        "kalshi-ticker-1",
        "kalshi-ticker-2",
        "kalshi-trade-0",
        "kalshi-trade-1",
        "kalshi-trade-2",
        "kalshi-book-0",
        "kalshi-book-1",
        "kalshi-book-2",
        "kalshi-lifecycle",
    ]
    assert [s.channel for s in sharded] == [
        "ticker",
        "ticker",
        "ticker",
        "trade",
        "trade",
        "trade",
        "book",
        "book",
        "book",
        "lifecycle",
    ]
    ticker_subs = [json.loads(s.subscribe()[0])["params"]["market_tickers"] for s in sharded[:3]]
    assert ticker_subs == [many_tickers[:100], many_tickers[100:200], many_tickers[200:]]
    assert all(s.allow_send(frame) for s in sharded for frame in s.subscribe())

    assert kalshi_specs([], signer) == []  # nothing to follow: no socket
    only_lifecycle = kalshi_specs(["T1"], signer, kinds=("lifecycle",))
    assert [spec.name for spec in only_lifecycle] == ["kalshi-lifecycle"]
    # the global channel is the only one allowed without tickers, and it is never allowed with an empty list
    assert allow_kalshi_send(
        '{"id":1,"cmd":"subscribe","params":{"channels":["market_lifecycle_v2"]}}'
    )
    assert not allow_kalshi_send('{"id":1,"cmd":"subscribe","params":{"channels":["ticker"]}}')
    assert not allow_kalshi_send('{"id":1,"cmd":"subscribe","params":{"channels":["fill"]}}')
    assert not allow_kalshi_send('{"id":1,"cmd":"subscribe","params":{"channels":[]}}')
    with pytest.raises(ValueError, match="padded"):
        kalshi_specs(["T1", " T2 "], signer)
    with pytest.raises(ValueError, match="blank"):
        kalshi_specs(["T1", "   "], signer)
    with pytest.raises(ValueError, match="max_tickers_per_socket"):
        kalshi_specs(["T1"], signer, max_tickers_per_socket=0)
    with pytest.raises(ValueError, match="kinds"):
        kalshi_specs(["T1"], signer, kinds=())
    with pytest.raises(ValueError, match="unknown"):
        kalshi_specs(["T1"], signer, kinds=("ticker", "fill"))


def test_check_kalshi_frame_and_sequence_on_fixtures_and_bad_payloads() -> None:
    fixture_rows = [
        json.loads(line)
        for line in (_FIXTURES / "kalshi_examples.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(fixture_rows) >= 7
    for row in fixture_rows:
        payload = json.dumps(row["frame"], separators=(",", ":")).encode("utf-8")
        check_kalshi_frame(payload)
        seq = kalshi_sequence(payload)
        if row["type"] in {"trade", "orderbook_snapshot", "orderbook_delta"}:
            assert isinstance(seq, int)
            assert seq == row["frame"]["seq"]
        else:
            assert seq is None

    check_kalshi_frame(b'{"type":"error","id":1,"msg":{"code":6,"msg":"bad"}}')
    assert kalshi_sequence(b'{"type":"error","id":1,"msg":{"code":6,"msg":"bad"}}') is None

    for bad in (
        b"not json",
        b"",
        b"[]",
        b"[1,2]",
        b"123",
        b'"text"',
        b"{}",
        b'{"type":1}',
        b'{"type":""}',
    ):
        with pytest.raises(ValueError):
            check_kalshi_frame(bad)
        with pytest.raises(ValueError):
            kalshi_sequence(bad)

    for bad_seq in (
        b'{"type":"trade"}',
        b'{"type":"trade","seq":"1"}',
        b'{"type":"orderbook_snapshot","seq":true}',
        b'{"type":"orderbook_delta","seq":null}',
    ):
        check_kalshi_frame(bad_seq)
        with pytest.raises(ValueError):
            kalshi_sequence(bad_seq)


def test_select_tickers_filters_edges_timezones_dedupes_and_skips_malformed() -> None:
    now_utc = datetime(2026, 6, 15, 18, 0, 0, tzinfo=UTC)
    edt = timezone(timedelta(hours=-4))
    now_edt = now_utc.astimezone(edt)

    with pytest.raises(ValueError, match="timezone-aware"):
        select_tickers([], now=datetime(2026, 6, 15, 18, 0, 0))

    markets: list[Any] = [
        "not-a-mapping",
        {"ticker": "", "status": "open", "close_time": "2026-06-15T19:00:00Z"},
        {"ticker": "   ", "status": "active", "close_time": "2026-06-15T19:00:00Z"},
        {
            "ticker": "OPEN-EXP",
            "status": "open",
            "expected_expiration_time": "2026-06-15T20:00:00Z",
            "close_time": "2026-06-25T20:00:00Z",
        },
        {
            "ticker": "ACTIVE-CLOSE-FALLBACK",
            "status": "active",
            "expected_expiration_time": None,
            "close_time": "2026-06-15T15:00:00-04:00",
        },
        {
            "ticker": "EDGE-START",
            "status": "open",
            "expected_expiration_time": "2026-06-15T06:00:00Z",
        },
        {
            "ticker": "OUT-BEFORE",
            "status": "open",
            "expected_expiration_time": "2026-06-15T05:59:59Z",
        },
        {
            "ticker": "EDGE-END",
            "status": "active",
            "expected_expiration_time": "2026-06-17T00:00:00Z",
        },
        {
            "ticker": "OUT-AFTER",
            "status": "open",
            "expected_expiration_time": "2026-06-17T00:00:01Z",
        },
        {
            "ticker": "CLOSED-SKIP",
            "status": "closed",
            "expected_expiration_time": "2026-06-15T19:00:00Z",
        },
        {
            "ticker": "FINALIZED-SKIP",
            "status": "finalized",
            "expected_expiration_time": "2026-06-15T19:00:00Z",
        },
        {
            "ticker": "MISSING-TIME",
            "status": "open",
            "open_time": "2026-06-15T12:00:00Z",
        },
        {
            "ticker": "BAD-TIME",
            "status": "open",
            "expected_expiration_time": "not-a-timestamp",
            "close_time": "still-bad",
        },
        {
            "ticker": "OPEN-EXP",
            "status": "active",
            "close_time": "2026-06-15T21:00:00Z",
        },
        {
            "ticker": "MALFORMED-EXP-GOOD-CLOSE",
            "status": "open",
            "expected_expiration_time": "TBD",
            "close_time": "2026-06-15T22:00:00Z",
        },
    ]

    assert select_tickers(markets, now=now_edt) == [
        "OPEN-EXP",
        "ACTIVE-CLOSE-FALLBACK",
        "EDGE-START",
        "EDGE-END",
        "MALFORMED-EXP-GOOD-CLOSE",
    ]
    assert select_tickers(markets, now=now_utc, horizon_hours=5.0) == [
        "OPEN-EXP",
        "ACTIVE-CLOSE-FALLBACK",
        "EDGE-START",
        "MALFORMED-EXP-GOOD-CLOSE",
    ]


@respx.mock
@pytest.mark.asyncio
async def test_fetch_open_markets_follows_cursor_and_warns_on_truncation(
    http: HttpClient, caplog: pytest.LogCaptureFixture
) -> None:
    assert DEFAULT_MARKET_PAGES == 5
    seen_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen_params.append(params)
        cursor = params.get("cursor", "")
        if not cursor:
            return httpx.Response(200, json={"markets": [{"ticker": "M1"}], "cursor": "c2"})
        if cursor == "c2":
            return httpx.Response(200, json={"markets": [{"ticker": "M2"}], "cursor": "c3"})
        return httpx.Response(200, json={"markets": [{"ticker": "M3"}], "cursor": ""})

    respx.get("https://api.elections.kalshi.com/trade-api/v2/markets").mock(side_effect=handler)

    with caplog.at_level(logging.WARNING, logger="baseballpy.sources.kalshi.ws"):
        async with asyncio.timeout(10):
            markets = await fetch_open_markets(http, "KXMLBGAME")

    assert markets == [{"ticker": "M1"}, {"ticker": "M2"}, {"ticker": "M3"}]
    assert seen_params == [
        {"series_ticker": "KXMLBGAME", "status": "open", "limit": "1000"},
        {"series_ticker": "KXMLBGAME", "status": "open", "limit": "1000", "cursor": "c2"},
        {"series_ticker": "KXMLBGAME", "status": "open", "limit": "1000", "cursor": "c3"},
    ]
    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []

    seen_params.clear()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="baseballpy.sources.kalshi.ws"):
        async with asyncio.timeout(10):
            truncated = await fetch_open_markets(http, "KXMLBGAME", pages=2)

    assert truncated == [{"ticker": "M1"}, {"ticker": "M2"}]
    assert len(seen_params) == 2
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "cursor" in warnings[0]

    with pytest.raises(ValueError, match="blank"):
        await fetch_open_markets(http, "   ")
    with pytest.raises(ValueError, match="non-negative"):
        await fetch_open_markets(http, "KXMLBGAME", pages=-1)


@pytest.mark.asyncio
async def test_kalshi_book_spec_runs_end_to_end_with_recorder(  # noqa: PLR0915
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake_access_id = "FAKE-KALSHI-ACCESS-ID-999"
    fake_sig_prefix = "FAKE-KALSHI-SIG-XYZ"
    signer = _FakeSigner(fake_access_id, fake_sig_prefix)

    seen_headers: list[dict[str, str]] = []
    seen_subs: list[str] = []
    conn_count = 0

    expected_sub = '{"id":1,"cmd":"subscribe","params":{"channels":["orderbook_delta"],"market_tickers":["M1","M2"]}}'

    async def handler(connection: ServerConnection) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        assert connection.request is not None
        seen_headers.append(
            {
                "key": connection.request.headers.get("KALSHI-ACCESS-KEY", ""),
                "ts": connection.request.headers.get("KALSHI-ACCESS-TIMESTAMP", ""),
                "sig": connection.request.headers.get("KALSHI-ACCESS-SIGNATURE", ""),
            }
        )
        sub = str(await connection.recv())
        seen_subs.append(sub)
        await connection.send(
            json.dumps(
                {
                    "type": "subscribed",
                    "id": 1,
                    "msg": {"channel": "orderbook_delta", "sid": idx},
                    "sending_ts_ms": 1000 + idx,
                },
                separators=(",", ":"),
            )
        )
        if idx == 1:
            await connection.send(
                json.dumps(
                    {
                        "type": "orderbook_snapshot",
                        "sid": 1,
                        "seq": 1,
                        "msg": {"market_ticker": "M1"},
                        "sending_ts_ms": 1010,
                    },
                    separators=(",", ":"),
                )
            )
            await connection.send(
                json.dumps(
                    {
                        "type": "orderbook_delta",
                        "sid": 1,
                        "seq": 2,
                        "msg": {"market_ticker": "M1", "delta_fp": "1.00"},
                        "sending_ts_ms": 1020,
                    },
                    separators=(",", ":"),
                )
            )
            await connection.send(
                json.dumps(
                    {
                        "type": "orderbook_delta",
                        "sid": 1,
                        "seq": 4,
                        "msg": {"market_ticker": "M1", "delta_fp": "2.00"},
                        "sending_ts_ms": 1040,
                    },
                    separators=(",", ":"),
                )
            )
            await connection.wait_closed()
        else:
            await connection.send(
                json.dumps(
                    {
                        "type": "orderbook_snapshot",
                        "sid": 2,
                        "seq": 1,
                        "msg": {"market_ticker": "M2", "fresh": True},
                        "sending_ts_ms": 2010,
                    },
                    separators=(",", ":"),
                )
            )
            await connection.wait_closed()

    audit = AuditLogger(AuditConfig(base_dir=tmp_path))

    with caplog.at_level(logging.DEBUG, logger="baseballpy"):
        async with _ws_server(handler) as url:
            specs = kalshi_specs(["M1", "M2"], signer, kinds=("book",), url=url)
            assert len(specs) == 1
            spec = specs[0]
            lake, quarantine, recorder = _make_recorder(tmp_path, specs, audit=audit)
            stop = asyncio.Event()
            task: asyncio.Task[dict[str, SocketStats]] = asyncio.create_task(recorder.run(stop))
            try:
                async with asyncio.timeout(10):
                    while True:
                        journals = _read_journals(lake, "kalshi")
                        if len(journals) >= 2:
                            recv2 = [
                                r.payload
                                for r in journals[1][2]
                                if r.kind == "message" and r.direction == "recv"
                            ]
                            if any(b'"orderbook_snapshot"' in payload for payload in recv2):
                                break
                        await asyncio.sleep(0.02)
                    stop.set()
                    stats = await task
            finally:
                if not task.done():
                    task.cancel()

    assert len(signer.calls) == 2
    assert signer.calls == [("GET", WS_PATH), ("GET", WS_PATH)]
    assert seen_headers == [
        {
            "key": fake_access_id,
            "ts": "1700000000001",
            "sig": f"{fake_sig_prefix}-1",
        },
        {
            "key": fake_access_id,
            "ts": "1700000000002",
            "sig": f"{fake_sig_prefix}-2",
        },
    ]
    assert seen_subs == [expected_sub, expected_sub]

    assert stats[spec.name].connections == 2
    assert stats[spec.name].gaps == 1
    assert stats[spec.name].quarantined == 0
    assert list(quarantine.config.quarantine_dir.rglob("*.jsonl")) == []

    journals = _read_journals(lake, "kalshi")
    assert len(journals) == 2
    _, h1, r1 = journals[0]
    _, _, r2 = journals[1]

    gaps1 = [json.loads(r.payload.decode("utf-8")) for r in r1 if r.kind == "gap"]
    assert len(gaps1) == 1
    assert gaps1[0]["reason"] == "sequence"
    assert gaps1[0]["previous_connection_id"] == h1["connection_id"]

    gaps2 = [json.loads(r.payload.decode("utf-8")) for r in r2 if r.kind == "gap"]
    assert len(gaps2) == 1
    assert gaps2[0]["reason"] == "sequence"
    assert gaps2[0]["previous_connection_id"] == h1["connection_id"]

    sends2 = [r.payload for r in r2 if r.kind == "message" and r.direction == "send"]
    assert sends2 == [expected_sub.encode("utf-8")]

    recv2 = [
        json.loads(r.payload.decode("utf-8"))
        for r in r2
        if r.kind == "message" and r.direction == "recv"
    ]
    assert [msg["type"] for msg in recv2] == ["subscribed", "orderbook_snapshot"]
    assert recv2[1]["seq"] == 1

    assert audit.log_path.is_file()
    forbidden_bytes = (
        fake_access_id.encode("utf-8"),
        fake_sig_prefix.encode("utf-8"),
    )
    for path in tmp_path.rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        for needle in forbidden_bytes:
            assert needle not in raw, f"secret leaked into {path}"
    for _, header, records in journals:
        header_text = json.dumps(header)
        assert fake_access_id not in header_text
        assert fake_sig_prefix not in header_text
        for rec in records:
            for needle in forbidden_bytes:
                assert needle not in rec.payload
                assert needle not in rec.channel.encode("utf-8")
    assert fake_access_id not in caplog.text
    assert fake_sig_prefix not in caplog.text


def test_update_subscription_and_id_rules_are_strict() -> None:
    def frame(cmd: str, params: dict[str, object] | None, id_: int = 1) -> str:
        body: dict[str, object] = {"id": id_, "cmd": cmd}
        if params is not None:
            body["params"] = params
        return json.dumps(body, separators=(",", ":"))

    ok = {"sids": [1], "market_tickers": ["T1"], "action": "add_markets"}
    assert allow_kalshi_send(frame("update_subscription", ok))
    assert not allow_kalshi_send(frame("update_subscription", {**ok, "action": "place_order"}))
    assert not allow_kalshi_send(frame("update_subscription", {"action": "add_markets"}))  # no sids
    assert not allow_kalshi_send(
        frame("update_subscription", {"sids": [1], "action": "add_markets"})
    )  # no tickers
    assert not allow_kalshi_send(frame("update_subscription", {"market_tickers": ["T1"]}))
    assert not allow_kalshi_send(frame("list_subscriptions", None, id_=0))
    assert not allow_kalshi_send(frame("list_subscriptions", None, id_=-3))
    sub = {"channels": ["ticker"], "market_tickers": [" T1 "]}
    assert not allow_kalshi_send(frame("subscribe", sub))


def test_allow_list_never_raises_on_odd_channel_items_and_lifecycle_seq_is_tracked() -> None:
    for bad in ("[{}]", "[[]]", "[1]", "[null]", "[true]", "[]", '"market_lifecycle_v2"', "{}"):
        frame = f'{{"id":1,"cmd":"subscribe","params":{{"channels":{bad}}}}}'
        assert allow_kalshi_send(frame) is False, frame
    # the market lifecycle and event lifecycle frames share one gapless seq per sid (checked on a real journal)
    for frame_type in ("market_lifecycle_v2", "event_lifecycle"):
        payload = json.dumps({"type": frame_type, "sid": 1, "seq": 7, "msg": {}}).encode("utf-8")
        assert kalshi_sequence(payload) == 7
    with pytest.raises(ValueError, match="seq"):
        kalshi_sequence(b'{"type":"market_lifecycle_v2","sid":1,"msg":{}}')
