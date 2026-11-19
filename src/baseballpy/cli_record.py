"""CLI: ``baseballpy record markets`` and ``baseballpy record replay`` (OpenSpec ``market-recorder``)."""

import asyncio
import contextlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from baseballpy.core.audit import (
    STATUS_FAILURE,
    STATUS_SUCCESS,
    AuditEvent,
    AuditLogger,
    get_audit_logger,
)
from baseballpy.core.clock import ClockCheck, check_clock, drift_changed, us_to_iso
from baseballpy.core.config import MARKET_WS_DIRNAME, ClockConfig, LakeConfig
from baseballpy.core.hostlock import release_all
from baseballpy.core.http import HttpClient, get_http_client
from baseballpy.core.marketjournal import MarketRecord, read_market_journal
from baseballpy.core.marketsegments import convert_all
from baseballpy.core.recorder import Recorder, SocketSpec, SocketStats
from baseballpy.database import BaseballDatabase
from baseballpy.sources.kalshi.extractor import KalshiExtractor
from baseballpy.sources.kalshi.signing import KalshiSigner
from baseballpy.sources.kalshi.ws import (
    DEFAULT_MAX_TICKERS_PER_SOCKET,
    GLOBAL_KINDS,
    HeaderSigner,
    fetch_open_markets,
    kalshi_specs,
    select_tickers,
)
from baseballpy.sources.polymarket.extractor import PolymarketExtractor
from baseballpy.sources.polymarket.ws import (
    MAX_TOKENS_PER_SOCKET,
    fetch_open_events,
    market_specs,
    select_tokens,
    sports_spec,
)

console = Console()

_KALSHI_ENV_HINT = "BASEBALLPY_KALSHI_KEY_ID and BASEBALLPY_KALSHI_PRIVATE_KEY_PATH"
_CLICK_EXIT_ERRORS = (click.ClickException, click.Abort, click.exceptions.Exit)


@dataclass(frozen=True, slots=True)
class MarketPlan:
    """Planned websocket specs, per-socket item counts, and planning notes/errors."""

    specs: tuple[SocketSpec, ...]
    item_counts: dict[str, int]
    notes: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def _format_offset(offset_ms: float | None) -> str:
    """Format a clock offset in milliseconds for human-readable output."""
    return "unavailable" if offset_ms is None else f"{offset_ms:+.2f} ms"


def _print_clock_check(check: ClockCheck, config: ClockConfig) -> None:
    """Print the one-line SNTP verdict and any non-fatal clock warning."""
    server = check.server or "none"
    console.print(
        f"Clock check: verdict={check.verdict}, offset={_format_offset(check.offset_ms)}, server={server}"
    )
    if check.verdict == "unreachable":
        console.print(
            "[yellow]Warning: SNTP servers unreachable; continuing with local arrival clock.[/yellow]"
        )
    elif check.verdict == "warn":
        console.print(
            f"[yellow]Warning: clock offset {_format_offset(check.offset_ms)} exceeds warn threshold "
            f"({config.warn_ms:.1f} ms).[/yellow]"
        )


def _assign_polymarket_counts(
    specs: Sequence[SocketSpec],
    tokens: Sequence[str],
    item_counts: dict[str, int],
) -> None:
    """Record subscribed token counts for each planned Polymarket market spec."""
    for index, spec in enumerate(specs):
        if len(specs) == 1:
            item_counts[spec.name] = len(tokens)
        else:
            start = index * MAX_TOKENS_PER_SOCKET
            item_counts[spec.name] = len(tokens[start : start + MAX_TOKENS_PER_SOCKET])


def _assign_kalshi_counts(
    specs: Sequence[SocketSpec],
    tickers: Sequence[str],
    item_counts: dict[str, int],
) -> None:
    """Record subscribed ticker counts for each planned Kalshi socket spec."""
    if not specs:
        return
    shards = [
        tickers[start : start + DEFAULT_MAX_TICKERS_PER_SOCKET]
        for start in range(0, len(tickers), DEFAULT_MAX_TICKERS_PER_SOCKET)
    ]
    seen: dict[str, int] = {}
    for spec in specs:
        if spec.channel in GLOBAL_KINDS:  # a global channel carries every market: no ticker list
            item_counts[spec.name] = 0
            continue
        index = seen.get(spec.channel, 0)
        seen[spec.channel] = index + 1
        item_counts[spec.name] = len(shards[index]) if index < len(shards) else 0


async def _plan_polymarket(
    http: HttpClient,
    *,
    now: datetime,
    horizon_hours: float,
    tag_id: int | None,
    sports_socket: bool,
    max_tokens: int,
    pages: int,
) -> tuple[list[SocketSpec], dict[str, int]]:
    """Plan Polymarket market and optional sports websocket specs."""
    resolved_tag_id = (
        await asyncio.to_thread(
            lambda: PolymarketExtractor(http=http, store_raw=False).sport_tag_id()
        )
        if tag_id is None
        else tag_id
    )
    events = await fetch_open_events(http, resolved_tag_id, pages=pages)
    raw_tokens = select_tokens(events, now=now, horizon_hours=horizon_hours)
    tokens = list(dict.fromkeys(raw_tokens))[:max_tokens]
    specs = list(market_specs(tokens, http))
    counts: dict[str, int] = {}
    _assign_polymarket_counts(specs, tokens, counts)
    if sports_socket:
        sports = sports_spec()
        specs.append(sports)
        counts[sports.name] = 0
    return specs, counts


async def _plan_kalshi(
    http: HttpClient,
    signer: HeaderSigner,
    *,
    now: datetime,
    horizon_hours: float,
    series: Sequence[str],
    max_tokens: int,
    pages: int,
) -> tuple[list[SocketSpec], dict[str, int]]:
    """Plan Kalshi websocket specs across configured or in-scope MLB series."""
    if series:
        series_tickers = [item for item in series if item.strip()]
    else:
        records = await asyncio.to_thread(
            lambda: KalshiExtractor(http=http, store_raw=False).series()
        )
        series_tickers = [
            str(record["ticker"])
            for record in records
            if isinstance(record, Mapping) and record.get("ticker")
        ]
    markets: list[dict[str, Any]] = []
    for series_ticker in series_tickers:
        markets.extend(await fetch_open_markets(http, series_ticker, pages=pages))
    raw_tickers = select_tickers(markets, now=now, horizon_hours=horizon_hours)
    tickers = list(dict.fromkeys(raw_tickers))[:max_tokens]
    specs = list(kalshi_specs(tickers, signer))
    counts: dict[str, int] = {}
    _assign_kalshi_counts(specs, tickers, counts)
    return specs, counts


async def plan_specs(
    http: HttpClient,
    *,
    source: str = "all",
    horizon_hours: float = 30.0,
    tag_id: int | None = None,
    series: Sequence[str] = (),
    sports_socket: bool = True,
    max_tokens: int = 2000,
    pages: int = 10,
    now: datetime | None = None,
    signer: HeaderSigner | None = None,
) -> MarketPlan:
    """Plan websocket ``SocketSpec`` entries for ``polymarket``, ``kalshi``, or ``all``."""
    current_now = datetime.now(UTC) if now is None else now
    specs: list[SocketSpec] = []
    item_counts: dict[str, int] = {}
    notes: list[str] = []
    errors: list[str] = []

    if source in ("polymarket", "all"):
        try:
            poly_specs, poly_counts = await _plan_polymarket(
                http,
                now=current_now,
                horizon_hours=horizon_hours,
                tag_id=tag_id,
                sports_socket=sports_socket,
                max_tokens=max_tokens,
                pages=pages,
            )
        except Exception as exc:
            if isinstance(exc, _CLICK_EXIT_ERRORS):
                raise
            errors.append(f"polymarket planning failed ({type(exc).__name__})")
        else:
            specs.extend(poly_specs)
            item_counts.update(poly_counts)

    if source in ("kalshi", "all"):
        try:
            active_signer = KalshiSigner.from_config() if signer is None else signer
            if active_signer is None:
                if source == "kalshi":
                    errors.append(f"Kalshi credentials not configured; set {_KALSHI_ENV_HINT}.")
                else:
                    notes.append(f"Kalshi skipped: set {_KALSHI_ENV_HINT} to record Kalshi.")
            else:
                kalshi_list, kalshi_counts = await _plan_kalshi(
                    http,
                    active_signer,
                    now=current_now,
                    horizon_hours=horizon_hours,
                    series=series,
                    max_tokens=max_tokens,
                    pages=pages,
                )
                specs.extend(kalshi_list)
                item_counts.update(kalshi_counts)
        except Exception as exc:
            if isinstance(exc, _CLICK_EXIT_ERRORS):
                raise
            errors.append(f"kalshi planning failed ({type(exc).__name__})")

    return MarketPlan(
        specs=tuple(specs),
        item_counts=item_counts,
        notes=tuple(notes),
        errors=tuple(errors),
    )


def _print_plan_table(plan: MarketPlan) -> None:
    """Print the planned sockets and their subscribed item counts."""
    table = Table(title="Planned market sockets")
    table.add_column("Socket", style="cyan", overflow="fold")
    table.add_column("Source", style="blue")
    table.add_column("Channel")
    table.add_column("Subscribed items", justify="right", style="green")
    for spec in plan.specs:
        count = plan.item_counts.get(spec.name, 0)
        table.add_row(spec.name, spec.source, spec.channel, f"{count:,}")
    console.print(table)


def _print_stats_table(
    specs: Sequence[SocketSpec],
    stats: Mapping[str, SocketStats],
    lake: LakeConfig,
) -> None:
    """Print final per-socket recording statistics and raw journal folders."""
    table = Table(title="Market recording summary")
    table.add_column("Socket", style="cyan", overflow="fold")
    table.add_column("Connections", justify="right")
    table.add_column("Messages", justify="right", style="green")
    table.add_column("Gaps", justify="right")
    table.add_column("Quarantined", justify="right")
    table.add_column("Queue high water", justify="right")
    for spec in specs:
        s = stats.get(spec.name, SocketStats())
        table.add_row(
            spec.name,
            f"{s.connections:,}",
            f"{s.messages:,}",
            f"{s.gaps:,}",
            f"{s.quarantined:,}",
            f"{s.queue_high_water:,}",
        )
    console.print(table)
    for src in sorted({spec.source for spec in specs}):
        console.print(
            f"Journal path ({src}): [cyan]{lake.raw_root / src / MARKET_WS_DIRNAME}[/cyan]"
        )


async def _cancel_task(task: asyncio.Task[Any]) -> None:
    """Cancel ``task`` if still pending and await it, suppressing ``CancelledError``."""
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def watch_clock(
    stop: asyncio.Event,
    config: ClockConfig,
    initial: ClockCheck,
    *,
    interval_s: float | None = None,
    audit: AuditLogger | None = None,
) -> None:
    """Periodically re-check SNTP drift while recording and warn on drift or refuse verdicts."""
    sleep_s = config.recheck_interval_s if interval_s is None else interval_s
    audit_logger = get_audit_logger() if audit is None else audit
    previous = initial
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=sleep_s)
        if stop.is_set():
            return
        try:
            latest = await asyncio.to_thread(check_clock, config)
            await asyncio.to_thread(audit_logger.log, latest.to_audit_event())
        except (OSError, ValueError) as exc:
            console.print(
                f"[yellow]Warning: clock re-check failed ({type(exc).__name__}); "
                "recording continues.[/yellow]"
            )
            continue
        if (
            drift_changed(previous, latest, config.drift_warn_ms)
            and previous.offset_ms is not None
            and latest.offset_ms is not None
        ):
            console.print(
                f"[yellow]Warning: clock drift changed from {previous.offset_ms:+.2f} ms to "
                f"{latest.offset_ms:+.2f} ms (limit {config.drift_warn_ms:.1f} ms).[/yellow]"
            )
        if latest.verdict == "refuse":
            console.print(
                f"[yellow]Warning: clock offset {_format_offset(latest.offset_ms)} exceeds refuse "
                f"threshold ({config.refuse_ms:.1f} ms); continuing recording.[/yellow]"
            )
        if latest.offset_ms is not None:
            previous = latest


async def _run_recording(
    lake: LakeConfig,
    specs: Sequence[SocketSpec],
    clock_config: ClockConfig,
    initial_check: ClockCheck,
    duration_seconds: float | None,
) -> dict[str, SocketStats]:
    """Run ``Recorder``, the periodic clock watcher, and an optional stop timer."""
    audit = get_audit_logger()
    recorder = Recorder(lake, specs, audit=audit)
    stop = asyncio.Event()

    async def _stop_after(delay: float) -> None:
        await asyncio.sleep(delay)
        stop.set()

    watcher_task = asyncio.create_task(watch_clock(stop, clock_config, initial_check, audit=audit))
    timer_task = (
        asyncio.create_task(_stop_after(duration_seconds)) if duration_seconds is not None else None
    )
    try:
        return await recorder.run(stop)
    finally:
        stop.set()
        pending = [watcher_task] + ([timer_task] if timer_task is not None else [])
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@click.group("record")
def record_group() -> None:
    """Record live prediction-market websocket feeds and inspect stored journals."""


@record_group.command("markets")
@click.option(
    "--source",
    type=click.Choice(["polymarket", "kalshi", "all"]),
    default="all",
    show_default=True,
    help="Market source(s) to record.",
)
@click.option(
    "--horizon-hours",
    type=click.FloatRange(min=0, min_open=True),
    default=30.0,
    show_default=True,
    help="Select markets expiring or starting within this many hours.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Plan sockets and print the summary table without connecting.",
)
@click.option(
    "--duration-seconds",
    type=click.FloatRange(min=0, min_open=True),
    default=None,
    help="Stop automatically after this many seconds (for smoke runs).",
)
@click.option(
    "--require-clock-check/--no-require-clock-check",
    default=True,
    show_default=True,
    help="Refuse to start when SNTP clock offset exceeds the configured limit.",
)
@click.option(
    "--tag-id",
    type=int,
    default=None,
    help="Override the Polymarket sport tag id.",
)
@click.option(
    "--series",
    "series",
    multiple=True,
    help="Override the Kalshi series ticker(s) (repeatable).",
)
@click.option(
    "--sports-socket/--no-sports-socket",
    default=True,
    show_default=True,
    help="Include the Polymarket live sports-scores websocket.",
)
@click.option(
    "--max-tokens",
    type=click.IntRange(min=1),
    default=2000,
    show_default=True,
    help="Maximum number of Polymarket tokens and Kalshi tickers to keep.",
)
@click.option(
    "--pages",
    type=click.IntRange(min=1),
    default=10,
    show_default=True,
    help="Maximum pages to fetch per market listing.",
)
def markets_cmd(
    source: str,
    horizon_hours: float,
    dry_run: bool,
    duration_seconds: float | None,
    require_clock_check: bool,
    tag_id: int | None,
    series: tuple[str, ...],
    sports_socket: bool,
    max_tokens: int,
    pages: int,
) -> None:
    """Record live Polymarket and Kalshi market websockets into raw journals."""
    clock_config = ClockConfig()
    initial_check = check_clock(clock_config)
    _print_clock_check(initial_check, clock_config)
    try:
        get_audit_logger().log(initial_check.to_audit_event())
    except OSError as exc:
        console.print(f"[yellow]Warning: audit log not written ({type(exc).__name__}).[/yellow]")
    if initial_check.should_refuse(require_clock_check):
        console.print(
            f"[red]Refusing to start recording: clock offset {_format_offset(initial_check.offset_ms)} "
            f"exceeds refuse limit ({clock_config.refuse_ms:.1f} ms). "
            "Pass --no-require-clock-check to continue anyway.[/red]"
        )
        raise SystemExit(2)

    http = get_http_client()
    plan = asyncio.run(
        plan_specs(
            http,
            source=source,
            horizon_hours=horizon_hours,
            tag_id=tag_id,
            series=series,
            sports_socket=sports_socket,
            max_tokens=max_tokens,
            pages=pages,
        )
    )
    # planning only needed the REST hosts for a moment; do not keep them locked for hours of recording
    release_all(LakeConfig().locks_root)
    for note in plan.notes:
        console.print(f"[yellow]{note}[/yellow]")
    for error in plan.errors:
        console.print(f"[red]{error}[/red]")
    if not plan.specs:
        console.print("[red]No market sockets planned to record.[/red]")
        raise SystemExit(1)

    _print_plan_table(plan)
    if dry_run:
        return

    lake = LakeConfig()
    try:
        stats = asyncio.run(
            _run_recording(lake, plan.specs, clock_config, initial_check, duration_seconds)
        )
    except KeyboardInterrupt:
        console.print("[yellow]Recording stopped (Ctrl-C).[/yellow]")
        for src in sorted({spec.source for spec in plan.specs}):
            console.print(
                f"Journal path ({src}): [cyan]{lake.raw_root / src / MARKET_WS_DIRNAME}[/cyan]"
            )
        return

    _print_stats_table(plan.specs, stats, lake)


def _format_kinds(records: Sequence[MarketRecord]) -> str:
    """Format record kind counts for the replay summary table."""
    if not records:
        return "-"
    counts = Counter(record.kind for record in records)
    return ", ".join(f"{kind} {count}" for kind, count in sorted(counts.items()))


def _collect_journal_files(ws_root: Path, date_str: str | None) -> tuple[list[Path], Path] | None:
    """Resolve matching ``*.journal.zst`` files, or ``None`` when the search folder is missing."""
    if date_str is not None:
        folder = ws_root / date_str
        if not folder.is_dir():
            return None
        return sorted(p for p in folder.glob("*.journal.zst") if p.is_file()), ws_root
    if not ws_root.is_dir():
        return None
    return sorted(p for p in ws_root.rglob("*.journal.zst") if p.is_file()), ws_root


def _write_replay_rows(
    handle: Any, rel_name: str, records: Sequence[MarketRecord], budget: int | None
) -> int:
    """Write up to ``budget`` records of one file as JSON lines (``None`` = all); return how many."""
    written = 0
    for record in records:
        if budget is not None and written >= budget:
            break
        row = {
            "file": rel_name,
            "kind": record.kind,
            "arrival_utc": us_to_iso(record.arrival_us),
            "conn_seq": record.conn_seq,
            "direction": record.direction,
            "channel": record.channel,
            "payload": record.payload.decode("utf-8", errors="replace"),
        }
        handle.write(json.dumps(row) + "\n")
        written += 1
    return written


@record_group.command("convert")
@click.option(
    "--source",
    type=click.Choice(["polymarket", "kalshi", "all"]),
    default="all",
    show_default=True,
    help="Market source whose journals to convert.",
)
@click.option("--date", "date_str", default=None, help="Only this UTC date (YYYY-MM-DD).")
@click.option(
    "--sync-db/--no-sync-db",
    default=True,
    show_default=True,
    help="Also refresh the DuckDB views so new tables can be queried at once.",
)
def convert_cmd(source: str, date_str: str | None, sync_db: bool) -> None:
    """Rebuild the typed Parquet tables from the stored journals (safe to run while recording)."""
    if date_str is not None:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
                raise ValueError(date_str)
            date.fromisoformat(date_str)
        except ValueError as exc:
            raise click.BadParameter("expected YYYY-MM-DD", param_hint="'--date'") from exc
    lake = LakeConfig()
    sources = ["polymarket", "kalshi"] if source == "all" else [source]
    table = Table(title="Journals converted")
    for column in ("Source", "Journal", "Rows", "Skipped", "Rejected", "Torn bytes", "Error"):
        table.add_column(column, overflow="fold")
    failures = 0
    total = 0
    for src in sources:
        for report in convert_all(lake, src, date=date_str):
            rows = ", ".join(f"{name} {count}" for name, count in sorted(report.rows.items()))
            skipped = ", ".join(f"{k} {v}" for k, v in sorted(report.skipped.items()))
            table.add_row(
                src,
                report.journal.name,
                rows or "-",
                skipped or "-",
                str(report.rejected),
                f"{report.torn_bytes:,}",
                report.error or "",
            )
            total += sum(report.rows.values())
            failures += 1 if report.error else 0
    console.print(table)
    console.print(f"{total:,} rows written. {failures} journal(s) could not be read.")
    if sync_db and total:
        BaseballDatabase(cache_config=lake).sync_views()
        console.print("DuckDB views refreshed.")
    try:
        get_audit_logger().log(
            AuditEvent(
                timestamp_utc=datetime.now(UTC).isoformat(),
                operation="market_convert",
                source=",".join(sources),
                status=STATUS_FAILURE if failures else STATUS_SUCCESS,
                records_count=total,
                destination=str(lake.processed_root),
            )
        )
    except OSError as exc:
        console.print(f"[yellow]Warning: audit log not written ({type(exc).__name__}).[/yellow]")
    if failures:
        raise SystemExit(1)


@record_group.command("replay")
@click.option(
    "--source",
    type=click.Choice(["polymarket", "kalshi"]),
    required=True,
    help="Market source whose raw journals to inspect.",
)
@click.option(
    "--date",
    "date_str",
    type=str,
    default=None,
    help="Optional UTC date folder (YYYY-MM-DD). Default: all dates.",
)
@click.option(
    "--jsonl",
    "jsonl_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Optional JSONL output file for decoded records.",
)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Maximum number of records written to --jsonl.",
)
def replay_cmd(
    source: str,
    date_str: str | None,
    jsonl_path: Path | None,
    limit: int | None,
) -> None:
    """Inspect stored market websocket journals without touching the network."""
    if date_str is not None:
        try:
            date.fromisoformat(date_str)
        except ValueError as exc:
            raise click.BadParameter("expected YYYY-MM-DD", param_hint="'--date'") from exc

    lake = LakeConfig()
    ws_root = lake.raw_root / source / MARKET_WS_DIRNAME
    found = _collect_journal_files(ws_root, date_str)
    if found is None or not found[0]:
        suffix = f" ({date_str})" if date_str is not None else ""
        console.print(f"no journals found for {source}{suffix}.")
        return

    files, root = found
    table = Table(title=f"Market journals ({source})")
    table.add_column("File", style="cyan", overflow="fold")
    table.add_column("Records", justify="right", style="green")
    table.add_column("First arrival (UTC)")
    table.add_column("Last arrival (UTC)")
    table.add_column("Kinds", overflow="fold")
    table.add_column("Torn bytes", justify="right")

    written = 0
    out = None
    if jsonl_path is not None:
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        out = jsonl_path.open("w", encoding="utf-8", newline="\n")
    try:
        for path in files:
            written += _replay_one(
                path, root, table, out, None if limit is None else limit - written
            )
    finally:
        if out is not None:
            out.close()

    console.print(table)
    if jsonl_path is not None:
        console.print(f"Wrote {written:,} record(s) to [cyan]{jsonl_path}[/cyan].")


def _replay_one(path: Path, root: Path, table: Table, out: Any, budget: int | None) -> int:
    """Add one journal's summary row to ``table`` and stream its records to ``out``; return lines written."""
    records, good_bytes = read_market_journal(path)
    torn_bytes = max(0, path.stat().st_size - good_bytes)
    rel_name = path.relative_to(root).as_posix()
    first_utc = us_to_iso(records[0].arrival_us) if records else "-"
    last_utc = us_to_iso(records[-1].arrival_us) if records else "-"
    table.add_row(
        rel_name,
        f"{len(records):,}",
        first_utc,
        last_utc,
        _format_kinds(records),
        f"{torn_bytes:,}",
    )
    if out is None or (budget is not None and budget <= 0):
        return 0
    return _write_replay_rows(out, rel_name, records, budget)


def register_record_command(main: click.Group) -> None:
    """Attach the ``record`` command group to ``main``."""
    main.add_command(record_group, "record")


__all__ = [
    "MarketPlan",
    "convert_cmd",
    "markets_cmd",
    "plan_specs",
    "record_group",
    "register_record_command",
    "replay_cmd",
    "watch_clock",
]
