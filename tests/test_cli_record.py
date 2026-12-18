"""Tests for ``baseballpy record markets`` and ``record replay`` (OpenSpec ``market-recorder``, task 7.1)."""

import ast
import asyncio
import json
import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner
from rich.console import Console

import baseballpy.cli_record as cli_record
from baseballpy.core.audit import AuditConfig, AuditLogger, get_audit_logger
from baseballpy.core.clock import ClockCheck, us_to_iso
from baseballpy.core.config import MARKET_WS_DIRNAME, ClockConfig, LakeConfig, reset_config
from baseballpy.core.marketjournal import MarketJournalWriter
from baseballpy.core.recorder import SocketSpec, SocketStats

_ORDER_ROUTE_RE = re.compile(
    r"(?i)(/orders|/portfolio|create_order|batch_orders|cancel_order|place_order)"
)


class _FakeClock:
    """Deterministic microsecond clock for writing test market journals."""

    def __init__(self, start_us: int = 1_700_000_000_000_000, step_us: int = 1_000) -> None:
        self._now_us = start_us
        self._step_us = step_us

    def advance(self, delta_us: int) -> None:
        self._now_us += delta_us

    def now_us(self) -> int:
        value = self._now_us
        self._now_us += self._step_us
        return value


class _FakeHttpClient:
    """Minimal dummy HttpClient passed through planning helpers without network I/O."""


class _FakeSigner:
    """Fake Kalshi signer emitting detectable credential marker values in headers."""

    def __init__(self, key_marker: str, sig_marker: str) -> None:
        self._key_marker = key_marker
        self._sig_marker = sig_marker

    def headers(self, method: str, url: str) -> dict[str, str]:
        return {
            "KALSHI-ACCESS-KEY": self._key_marker,
            "KALSHI-ACCESS-TIMESTAMP": "1700000000000",
            "KALSHI-ACCESS-SIGNATURE": self._sig_marker,
        }


@pytest.fixture(autouse=True)
def _clean_kalshi_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Ensure host Kalshi env vars never leak into CLI recorder tests."""
    for name in (
        "BASEBALLPY_KALSHI_KEY_ID",
        "BASEBALLPY_KALSHI_PRIVATE_KEY_PATH",
        "KALSHI_TOKEN",
        "KALSHI_PRIVATE_KEY_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    reset_config()
    yield
    reset_config()


@pytest.fixture
def cli_app() -> click.Group:
    """Build an isolated top-level Click group with ``record`` registered."""

    @click.group()
    def app() -> None:
        pass

    cli_record.register_record_command(app)
    return app


@pytest.fixture
def runner() -> CliRunner:
    """Click test runner."""
    return CliRunner()


def _install_fake_planners(
    monkeypatch: pytest.MonkeyPatch,
    *,
    signer: _FakeSigner | None = None,
    poly_tokens: list[str] | None = None,
    kalshi_tickers: list[str] | None = None,
    poly_error: Exception | None = None,
    kalshi_error: Exception | None = None,
) -> None:
    """Monkeypatch module-level planner dependencies in ``baseballpy.cli_record``."""

    class FakePolymarketExtractor:
        def __init__(self, *, http: object = None, store_raw: bool = False) -> None:
            self.store_raw = store_raw

        def sport_tag_id(self) -> int:
            if poly_error is not None:
                raise poly_error
            return 100381

    class FakeKalshiExtractor:
        def __init__(self, *, http: object = None, store_raw: bool = False) -> None:
            self.store_raw = store_raw

        def series(self) -> list[dict[str, str]]:
            if kalshi_error is not None:
                raise kalshi_error
            return [{"ticker": "KXMLBGAME"}]

    class FakeKalshiSigner:
        @classmethod
        def from_config(cls) -> _FakeSigner | None:
            return signer

    async def fake_fetch_open_events(
        http: Any, tag_id: int, *, pages: int = 10
    ) -> list[dict[str, Any]]:
        if poly_error is not None:
            raise poly_error
        return [{"id": "ev-1", "tag_id": tag_id, "pages": pages}]

    def fake_select_tokens(events: Any, *, now: datetime, horizon_hours: float = 30.0) -> list[str]:
        return list(["TOK-1", "TOK-2", "TOK-3"] if poly_tokens is None else poly_tokens)

    async def fake_fetch_open_markets(
        http: Any, series_ticker: str, *, pages: int = 10
    ) -> list[dict[str, Any]]:
        if kalshi_error is not None:
            raise kalshi_error
        return [{"ticker": "MKT-1", "series": series_ticker, "pages": pages}]

    def fake_select_tickers(
        markets: Any, *, now: datetime, horizon_hours: float = 30.0
    ) -> list[str]:
        return list(["K-1", "K-2"] if kalshi_tickers is None else kalshi_tickers)

    monkeypatch.setattr(cli_record, "get_http_client", lambda: _FakeHttpClient())
    monkeypatch.setattr(cli_record, "PolymarketExtractor", FakePolymarketExtractor)
    monkeypatch.setattr(cli_record, "fetch_open_events", fake_fetch_open_events)
    monkeypatch.setattr(cli_record, "select_tokens", fake_select_tokens)
    monkeypatch.setattr(cli_record, "KalshiSigner", FakeKalshiSigner)
    monkeypatch.setattr(cli_record, "KalshiExtractor", FakeKalshiExtractor)
    monkeypatch.setattr(cli_record, "fetch_open_markets", fake_fetch_open_markets)
    monkeypatch.setattr(cli_record, "select_tickers", fake_select_tickers)


def _ok_clock(offset_ms: float = 12.5, server: str = "time.google.com") -> ClockCheck:
    return ClockCheck(
        offset_ms=offset_ms,
        rtt_ms=8.0,
        server=server,
        verdict="ok",
        failures=(),
    )


def test_record_cli_module_has_no_websockets_or_order_routes() -> None:
    path = Path(cli_record.__file__)
    text = path.read_text(encoding="utf-8")
    assert _ORDER_ROUTE_RE.search(text) is None
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] != "websockets"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] != "websockets"


def test_record_markets_dry_run_prints_table_and_never_connects(
    cli_app: click.Group,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbid_recorder(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Recorder must not be constructed on --dry-run")

    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: _ok_clock())
    monkeypatch.setattr(cli_record, "Recorder", forbid_recorder)
    _install_fake_planners(
        monkeypatch,
        signer=_FakeSigner("MARKER-KEY-1", "MARKER-SIG-1"),
        poly_tokens=[f"T-{i}" for i in range(6)],
        kalshi_tickers=[f"K-{i}" for i in range(5)],
    )

    result = runner.invoke(cli_app, ["record", "markets", "--dry-run", "--max-tokens", "4"])
    assert result.exit_code == 0, result.output
    assert "polymarket-market" in result.output
    assert "polymarket-sports" in result.output
    assert "kalshi-ticker" in result.output
    assert "kalshi-trade" in result.output
    assert "kalshi-book" in result.output
    assert "4" in result.output
    assert "MARKER-KEY-1" not in result.output
    assert "MARKER-SIG-1" not in result.output


def test_record_markets_clock_verdicts_refuse_override_and_unreachable(
    cli_app: click.Group,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refuse_check = ClockCheck(
        offset_ms=512.0,
        rtt_ms=10.0,
        server="time.cloudflare.com",
        verdict="refuse",
        failures=(),
    )
    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: refuse_check)
    monkeypatch.setattr(
        cli_record,
        "Recorder",
        lambda *a, **kw: pytest.fail("Recorder must not run when clock refuses"),
    )
    _install_fake_planners(monkeypatch, signer=_FakeSigner("MK", "MS"))

    refused = runner.invoke(cli_app, ["record", "markets"])
    assert refused.exit_code == 2, refused.output
    assert "Refusing" in refused.output
    assert "512" in refused.output

    events = get_audit_logger().read_events()
    assert any(ev.operation == "clock_check" and ev.status == "FAILURE" for ev in events)

    overridden = runner.invoke(
        cli_app, ["record", "markets", "--no-require-clock-check", "--dry-run"]
    )
    assert overridden.exit_code == 0, overridden.output
    assert "polymarket-market" in overridden.output

    unreachable_check = ClockCheck(
        offset_ms=None,
        rtt_ms=None,
        server=None,
        verdict="unreachable",
        failures=("time.google.com: TimeoutError",),
    )
    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: unreachable_check)
    unreachable = runner.invoke(cli_app, ["record", "markets", "--dry-run"])
    assert unreachable.exit_code == 0, unreachable.output
    assert "Warning" in unreachable.output
    assert "unreachable" in unreachable.output


def test_record_markets_missing_kalshi_signer_behavior(
    cli_app: click.Group,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: _ok_clock())
    _install_fake_planners(monkeypatch, signer=None)

    kalshi_only = runner.invoke(cli_app, ["record", "markets", "--source", "kalshi", "--dry-run"])
    assert kalshi_only.exit_code == 1, kalshi_only.output
    assert "BASEBALLPY_KALSHI_KEY_ID" in kalshi_only.output
    assert "BASEBALLPY_KALSHI_PRIVATE_KEY_PATH" in kalshi_only.output

    both = runner.invoke(cli_app, ["record", "markets", "--source", "all", "--dry-run"])
    assert both.exit_code == 0, both.output
    assert "Kalshi skipped" in both.output
    assert "polymarket-market" in both.output
    assert "kalshi-ticker" not in both.output


def test_record_markets_partial_failure_keeps_other_source_and_both_failing_exits_1(
    cli_app: click.Group,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: _ok_clock())
    _install_fake_planners(
        monkeypatch,
        signer=_FakeSigner("MK", "MS"),
        poly_error=RuntimeError("do-not-print-this-detail"),
    )

    partial = runner.invoke(cli_app, ["record", "markets", "--source", "all", "--dry-run"])
    assert partial.exit_code == 0, partial.output
    assert "RuntimeError" in partial.output
    assert "do-not-print-this-detail" not in partial.output
    assert "kalshi-ticker" in partial.output
    assert "polymarket-market" not in partial.output

    _install_fake_planners(
        monkeypatch,
        signer=_FakeSigner("MK", "MS"),
        poly_error=RuntimeError("secret-poly-err"),
        kalshi_error=OSError("secret-kalshi-err"),
    )
    both_bad = runner.invoke(cli_app, ["record", "markets", "--source", "all", "--dry-run"])
    assert both_bad.exit_code == 1, both_bad.output
    assert "RuntimeError" in both_bad.output
    assert "OSError" in both_bad.output
    assert "secret-poly-err" not in both_bad.output
    assert "secret-kalshi-err" not in both_bad.output


def test_record_markets_full_run_duration_audit_and_no_secret_leak(
    tmp_path: Path,
    cli_app: click.Group,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BASEBALLPY_HOME", str(tmp_path))
    reset_config()
    get_audit_logger.reset()

    marker_key = "CRED-MARKER-KEY-9876"  # noqa: S105
    marker_sig = "CRED-MARKER-SIG-5432"
    signer = _FakeSigner(marker_key, marker_sig)

    captured: list[tuple[Sequence[SocketSpec], bool]] = []

    class FakeRecorder:
        def __init__(
            self,
            lake: LakeConfig,
            specs: Sequence[SocketSpec],
            *,
            audit: AuditLogger | None = None,
        ) -> None:
            self.lake = lake
            self.specs = tuple(specs)
            self.audit = audit

        async def run(self, stop: asyncio.Event) -> dict[str, SocketStats]:
            for spec in self.specs:
                if spec.headers is not None:
                    _ = spec.headers()
            await stop.wait()
            captured.append((self.specs, stop.is_set()))
            return {
                spec.name: SocketStats(
                    connections=1,
                    messages=15,
                    gaps=0,
                    quarantined=0,
                    queue_high_water=2,
                )
                for spec in self.specs
            }

    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: _ok_clock())
    monkeypatch.setattr(cli_record, "Recorder", FakeRecorder)
    _install_fake_planners(monkeypatch, signer=signer)

    result = runner.invoke(cli_app, ["record", "markets", "--duration-seconds", "0.2"])
    assert result.exit_code == 0, result.output
    assert len(captured) == 1
    assert captured[0][1] is True
    assert "Market recording summary" in result.output
    assert "polymarket-market" in result.output
    assert "kalshi-ticker" in result.output
    assert "15" in result.output
    assert MARKET_WS_DIRNAME in "".join(result.output.split())  # a long path wraps across lines

    events = get_audit_logger().read_events()
    clock_events = [ev for ev in events if ev.operation == "clock_check"]
    assert len(clock_events) == 1
    assert "verdict=ok" in clock_events[0].destination

    assert marker_key not in result.output
    assert marker_sig not in result.output
    for file_path in tmp_path.rglob("*"):
        if file_path.is_file():
            content = file_path.read_bytes()
            assert marker_key.encode("utf-8") not in content
            assert marker_sig.encode("utf-8") not in content


@pytest.mark.asyncio
async def test_clock_watcher_warns_on_drift_and_refuse_without_stopping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit = AuditLogger(AuditConfig(base_dir=tmp_path))
    stop = asyncio.Event()
    checks = iter(
        [
            ClockCheck(offset_ms=150.0, rtt_ms=5.0, server="s1", verdict="warn", failures=()),
            ClockCheck(offset_ms=420.0, rtt_ms=6.0, server="s1", verdict="refuse", failures=()),
        ]
    )

    def fake_check(_cfg: ClockConfig) -> ClockCheck:
        try:
            nxt = next(checks)
        except StopIteration:
            stop.set()
            return ClockCheck(
                offset_ms=420.0, rtt_ms=6.0, server="s1", verdict="refuse", failures=()
            )
        if nxt.verdict == "refuse":
            stop.set()
        return nxt

    monkeypatch.setattr(cli_record, "check_clock", fake_check)
    initial = ClockCheck(offset_ms=10.0, rtt_ms=5.0, server="s1", verdict="ok", failures=())
    cfg = ClockConfig(warn_ms=100.0, refuse_ms=250.0, drift_warn_ms=50.0, recheck_interval_s=0.01)

    await cli_record.watch_clock(stop, cfg, initial, interval_s=0.01, audit=audit)

    out = " ".join(capsys.readouterr().out.split())
    assert "clock drift changed" in out
    assert "150.00 ms" in out
    assert "exceeds refuse threshold" in out
    assert "continuing recording" in out
    logged = audit.read_events()
    assert [ev.operation for ev in logged] == ["clock_check", "clock_check"]


def test_record_replay_reads_journals_jsonl_limit_date_missing_and_torn(
    tmp_path: Path,
    cli_app: click.Group,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BASEBALLPY_HOME", str(tmp_path))
    monkeypatch.setattr(cli_record, "console", Console(width=400))
    reset_config()
    lake = LakeConfig(home=tmp_path)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)

    day1_us = (datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC) - epoch) // timedelta(microseconds=1)
    c1 = _FakeClock(day1_us, step_us=1_000)
    w1 = MarketJournalWriter(lake, "polymarket", clock=c1, max_messages=1)
    w1.append("market", b'{"ev":1}')
    w1.append("market", b"\xff\xfeodd-bytes")
    w1.append("market", b'{"reason":"closed"}', kind="gap")
    w1.close()

    day2_us = (datetime(2026, 11, 19, 15, 30, 0, tzinfo=UTC) - epoch) // timedelta(microseconds=1)
    c2 = _FakeClock(day2_us, step_us=1_000)
    w2 = MarketJournalWriter(lake, "polymarket", clock=c2, max_messages=1)
    w2.append("sports", b'{"score":"1-0"}')
    w2.close()
    torn_tail = b"\xde\xad\xbe\xef" * 4
    w2.path.write_bytes(w2.path.read_bytes() + torn_tail)

    all_res = runner.invoke(cli_app, ["record", "replay", "--source", "polymarket"])
    assert all_res.exit_code == 0, all_res.output
    assert w1.path.name in all_res.output
    assert w2.path.name in all_res.output
    assert "header 1" in all_res.output
    assert "message 2" in all_res.output
    assert "gap 1" in all_res.output
    assert str(len(torn_tail)) in all_res.output

    jsonl_out = tmp_path / "out" / "replay.jsonl"
    filtered = runner.invoke(
        cli_app,
        [
            "record",
            "replay",
            "--source",
            "polymarket",
            "--date",
            "2026-11-18",
            "--jsonl",
            str(jsonl_out),
            "--limit",
            "3",
        ],
    )
    assert filtered.exit_code == 0, filtered.output
    assert w1.path.name in filtered.output
    assert w2.path.name not in filtered.output

    lines = [
        json.loads(line)
        for line in jsonl_out.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) == 3
    expected_keys = {"file", "kind", "arrival_utc", "conn_seq", "direction", "channel", "payload"}
    assert all(set(row.keys()) == expected_keys for row in lines)
    assert lines[0]["kind"] == "header"
    assert lines[0]["arrival_utc"] == us_to_iso(day1_us + 1_000)
    assert "\ufffd" in lines[2]["payload"]
    assert "odd-bytes" in lines[2]["payload"]

    missing_source = runner.invoke(cli_app, ["record", "replay", "--source", "kalshi"])
    assert missing_source.exit_code == 0, missing_source.output
    assert "no journals found for kalshi" in missing_source.output

    missing_date = runner.invoke(
        cli_app, ["record", "replay", "--source", "polymarket", "--date", "2026-01-01"]
    )
    assert missing_date.exit_code == 0, missing_date.output
    assert "no journals found for polymarket" in missing_date.output


def test_register_record_command_exposes_help_for_group_and_subcommands(
    cli_app: click.Group,
    runner: CliRunner,
) -> None:
    top_help = runner.invoke(cli_app, ["record", "--help"])
    assert top_help.exit_code == 0, top_help.output
    assert "markets" in top_help.output
    assert "replay" in top_help.output

    markets_help = runner.invoke(cli_app, ["record", "markets", "--help"])
    assert markets_help.exit_code == 0, markets_help.output
    assert "--dry-run" in markets_help.output
    assert "--require-clock-check" in markets_help.output

    replay_help = runner.invoke(cli_app, ["record", "replay", "--help"])
    assert replay_help.exit_code == 0, replay_help.output
    assert "--jsonl" in replay_help.output
    assert "--limit" in replay_help.output


async def test_watch_clock_survives_failed_recheck(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stop = asyncio.Event()
    calls = {"n": 0}

    def flaky_check(_cfg: ClockConfig) -> ClockCheck:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("network down")
        stop.set()
        return _ok_clock()

    monkeypatch.setattr(cli_record, "check_clock", flaky_check)
    audit = AuditLogger(AuditConfig(enabled=False))
    cfg = ClockConfig(recheck_interval_s=0.01)
    async with asyncio.timeout(10):
        await cli_record.watch_clock(stop, cfg, _ok_clock(), interval_s=0.01, audit=audit)
    out = " ".join(capsys.readouterr().out.split())
    assert "clock re-check failed (OSError)" in out
    assert calls["n"] == 2


def test_record_replay_rejects_unpadded_date(
    tmp_path: Path, cli_app: click.Group, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASEBALLPY_HOME", str(tmp_path))
    reset_config()
    result = runner.invoke(
        cli_app, ["record", "replay", "--source", "polymarket", "--date", "2026-1-5"]
    )
    assert result.exit_code == 2


def test_record_markets_ctrl_c_stops_cleanly(
    tmp_path: Path, cli_app: click.Group, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASEBALLPY_HOME", str(tmp_path))
    reset_config()
    monkeypatch.setattr(cli_record, "check_clock", lambda _cfg: _ok_clock())
    _install_fake_planners(monkeypatch, signer=_FakeSigner("k", "s"))

    class InterruptedRecorder:
        def __init__(self, *_a: object, **_k: object) -> None:
            pass

        async def run(self, stop: asyncio.Event) -> dict[str, SocketStats]:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli_record, "Recorder", InterruptedRecorder)
    result = runner.invoke(cli_app, ["record", "markets"])
    assert result.exit_code == 0, result.output
    assert "stopped" in result.output.lower()


def test_record_convert_writes_tables_syncs_views_and_rejects_odd_dates(
    tmp_path: Path, cli_app: click.Group, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASEBALLPY_HOME", str(tmp_path))
    monkeypatch.setattr(cli_record, "console", Console(width=300))
    reset_config()
    lake = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(lake, "kalshi", max_messages=1)
    frame = {
        "type": "ticker",
        "sid": 1,
        "msg": {"market_ticker": "T1", "price_dollars": "0.5", "ts_ms": 1795054881215},
    }
    writer.append("ticker", json.dumps(frame).encode())
    writer.close()

    result = runner.invoke(cli_app, ["record", "convert", "--source", "kalshi"])
    assert result.exit_code == 0, result.output
    assert "1 rows written" in result.output
    assert "views refreshed" in result.output
    assert list(lake.processed_dir("kalshi", "ws_ticker").glob("part-*.parquet"))

    bad = runner.invoke(cli_app, ["record", "convert", "--date", "20261118"])
    assert bad.exit_code == 2


def test_kalshi_item_counts_follow_the_sockets_not_the_number_of_shards() -> None:
    from baseballpy.cli_record import _assign_kalshi_counts
    from baseballpy.sources.kalshi.ws import kalshi_specs

    class _Signer:
        def headers(self, method: str, url: str) -> dict[str, str]:
            return {}

    tickers = [f"KXMLB-{i:03d}" for i in range(250)]
    specs = kalshi_specs(tickers, _Signer())  # 3 shards x 3 channels + 1 global lifecycle socket
    counts: dict[str, int] = {}
    _assign_kalshi_counts(specs, tickers, counts)
    assert counts["kalshi-ticker-0"] == 100 and counts["kalshi-ticker-2"] == 50
    assert counts["kalshi-book-1"] == 100 and counts["kalshi-trade-2"] == 50
    assert counts["kalshi-lifecycle"] == 0  # every market, no ticker list
    one = kalshi_specs(tickers[:5], _Signer())
    counts = {}
    _assign_kalshi_counts(one, tickers[:5], counts)
    assert counts == {
        "kalshi-ticker": 5,
        "kalshi-trade": 5,
        "kalshi-book": 5,
        "kalshi-lifecycle": 0,
    }
