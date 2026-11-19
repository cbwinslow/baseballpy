"""Command-line interface for baseballpy."""

import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from baseballpy.cli_agent import register_agent_commands
from baseballpy.cli_backfill import register_backfill_command
from baseballpy.cli_cache import register_cache_commands
from baseballpy.cli_catalog import register_catalog_commands
from baseballpy.cli_compact import register_compact_command
from baseballpy.cli_db import register_db_commands
from baseballpy.cli_export import register_export_command
from baseballpy.cli_ingest import register_commands
from baseballpy.cli_live import register_live_command
from baseballpy.cli_quarantine import register_quarantine_commands
from baseballpy.cli_queue import register_queue_command
from baseballpy.cli_record import register_record_command
from baseballpy.cli_sample import register_sample_command
from baseballpy.cli_speed import register_speed_command
from baseballpy.cli_status import register_status_command
from baseballpy.cli_stream import register_stream_command
from baseballpy.clidocs import CLI_DOC_NAME, generate_cli_doc
from baseballpy.core.audit import default_audit_logger
from baseballpy.core.config import LakeConfig, find_project_root, resolve_home
from baseballpy.core.migrate import migrate_layout
from baseballpy.core.sources_lock import ENV_OVERRIDES, get_source_ref, load_lock, update_lock
from baseballpy.database import BaseballDatabase
from baseballpy.docsgen import generate_docs
from baseballpy.sinks.duckdb import DuckDBSink
from baseballpy.sinks.parquet import ParquetSink
from baseballpy.sources.statcast.extractor import StatcastExtractor

console = Console()


DATA_LICENSE_SUMMARY = """baseballpy is GPL-3.0-or-later and ships no data. Upstream terms apply to downloaded data:
  MLB / Statcast / Stats API : MLBAM copyright notice (non-commercial, non-bulk) http://gdx.mlb.com/components/copyright.txt
  Retrosheet                 : attribution required; https://www.retrosheet.org
  Lahman Database            : (c) SABR / Sean Lahman; https://sabr.org/lahman-database/
  Chadwick Register          : ODC-By 1.0; http://opendatacommons.org/licenses/by/1.0/
Details: docs/DATA_LICENSES.md"""


def _print_licenses(ctx: click.Context, _param: click.Parameter, value: bool) -> None:
    if value and not ctx.resilient_parsing:
        click.echo(DATA_LICENSE_SUMMARY)
        ctx.exit()


def use_utf8_streams() -> None:
    """Print UTF-8 on every OS: a Windows console or a redirected pipe defaults to a legacy code
    page, where table borders and accented names become '?' or raise (ADR 89). A no-op elsewhere."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None and (stream.encoding or "").lower().replace("-", "") != "utf8":
            reconfigure(encoding="utf-8", errors="replace")


@click.group()
@click.version_option()
@click.option(
    "--licenses",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_print_licenses,
    help="Show the license/attribution terms of the upstream data sources and exit.",
)
def main() -> None:
    """baseballpy: Fast, modular, and strongly-typed baseball data ingestion layer."""
    use_utf8_streams()


@main.command("home")
def home_cmd() -> None:
    """Show which data folder (the lake) is in use, why, and whether it exists."""
    home, reason = resolve_home()
    exists = home.is_dir()
    console.print(f"Data folder: [cyan]{home}[/cyan]")
    console.print(f"Chosen by:   {reason}")
    console.print(f"Exists:      {'yes' if exists else 'no (it is created by the first download)'}")
    if exists:
        console.print(
            "Layout:      " + ", ".join(sorted(p.name for p in home.iterdir() if p.is_dir())[:8])
        )
    root = find_project_root()
    old = root / ".baseballpy" if root else None
    if old is not None and old.is_dir() and old.resolve() != home:
        console.print(
            f"[yellow]Note:[/yellow] {old} is a data folder from the older per-project default "
            "(ADR 62) and is no longer used. Move it to the folder above, or point "
            "BASEBALLPY_HOME at it."
        )


@main.command("statcast")
@click.option("--start", "-s", type=str, required=True, help="Start date (YYYY-MM-DD)")
@click.option("--end", "-e", type=str, required=True, help="End date (YYYY-MM-DD)")
@click.option(
    "--destination",
    "-d",
    type=str,
    default=None,
    help="Target file (default: exports/statcast_pitches.<duckdb|parquet> inside the lake).",
)
@click.option(
    "--format",
    "-f",
    type=click.Choice(["duckdb", "parquet"]),
    default="duckdb",
    help="Output format",
)
@click.option("--table", "-t", type=str, default="statcast_pitches", help="DuckDB table name")
@click.option("--refresh", is_flag=True, help="Bypass local cache and force fresh download")
def statcast_cmd(
    start: str, end: str, destination: str | None, format: str, table: str, refresh: bool
) -> None:
    """Download one date range of Statcast pitches into a single file (not the lake).

    To fill the lake use `baseballpy ingest statcast --seasons YYYY`.
    """
    if destination is None:
        exports = LakeConfig().exports_root
        exports.mkdir(parents=True, exist_ok=True)
        destination = str(exports / f"statcast_pitches.{format}")
    console.print(
        f"[bold green]baseballpy[/bold green] - Fetching Statcast from [cyan]{start}[/cyan] to [cyan]{end}[/cyan]"
    )
    extractor = StatcastExtractor()
    arrow_table = extractor.extract(start_date=start, end_date=end, refresh=refresh)
    console.print(f"Extracted [bold]{len(arrow_table):,}[/bold] pitch records.")

    if format == "duckdb":
        sink = DuckDBSink()
        written = sink.write(arrow_table, destination=destination, table_name=table)
        console.print(
            f"Loaded [bold green]{written:,}[/bold green] rows into DuckDB [yellow]{destination}[/yellow] table [cyan]{table}[/cyan]."
        )
    elif format == "parquet":
        psink = ParquetSink()
        written = psink.write(arrow_table, destination=destination)
        console.print(
            f"Wrote [bold green]{written:,}[/bold green] rows to Parquet file [yellow]{destination}[/yellow]."
        )


@main.command("migrate-layout")
@click.option("--dry-run", is_flag=True, help="Print the plan without touching any file.")
@click.option(
    "--delete-old",
    is_flag=True,
    help="Delete migrated v1 files after verification (unknown files are never touched).",
)
def migrate_layout_cmd(dry_run: bool, delete_old: bool) -> None:
    """Migrate a v1 data lake (cache/<source>/...) to layout v2 (raw/ + processed/)."""
    from baseballpy.sources import catalog as source_catalog

    source_catalog.register_all()  # v1 Lahman files land in the registered (underscore) folders
    config = LakeConfig()
    report = migrate_layout(config, dry_run=dry_run, delete_old=delete_old)
    if report.already_migrated:
        console.print(
            f"[green]Lake at {config.home} is already on layout v2; nothing to do.[/green]"
        )
        return
    if not report.steps and not report.unknown:
        console.print(
            f"[dim]No v1 data found under {config.home / 'cache'}; nothing to migrate.[/dim]"
        )
        return
    if dry_run:
        plan = Table(title=f"Migration plan for {config.home} (dry run)")
        plan.add_column("v1 file", style="dim", overflow="fold")
        plan.add_column("v2 location", style="cyan", overflow="fold")
        for step in report.steps:
            plan.add_row(
                str(step.src.relative_to(config.home)), str(step.dst.relative_to(config.home))
            )
        console.print(plan)
    summary = Table(title="Migration summary", show_header=False)
    for label, count in report.summary_rows():
        summary.add_row(label, f"{count:,}")
    console.print(summary)
    for path in report.unknown:
        console.print(f"[yellow]unknown, left in place:[/yellow] {path}")
    if not dry_run and report.version_written:
        console.print("[bold green]Layout v2 VERSION written.[/bold green]")


@main.group()
def db() -> None:
    """Manage the DuckDB catalog (views over processed/ Parquet)."""
    pass


@db.command("sync")
def db_sync() -> None:
    """Create or refresh a DuckDB view for every dataset that has processed data."""
    database = BaseballDatabase()
    count = database.sync_views()
    console.print(
        f"Registered [bold green]{count}[/bold green] views in [yellow]{database.db_path}[/yellow]."
    )


@main.group()
def catalog() -> None:
    """Inspect and audit what the registry covers."""
    pass


@catalog.command("audit")
@click.option(
    "--source",
    "sources",
    multiple=True,
    type=click.Choice(["mlb_api", "statcast"]),
    help="Limit the audit to one source (repeatable). Default: all audited sources.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the findings as JSON.")
def catalog_audit(sources: tuple[str, ...], as_json: bool) -> None:
    """Compare provider-listed items with the registry (exit 1 on MISSING/REVIVED/ERROR)."""
    import json as _json

    from baseballpy.audit import run_audit
    from baseballpy.core.http import get_http_client

    findings = run_audit(get_http_client(), sources or ("mlb_api", "statcast"))
    if as_json:
        click.echo(
            _json.dumps(
                [
                    {
                        "kind": f.kind.value,
                        "source": f.source,
                        "item": f.item,
                        "evidence": f.evidence,
                    }
                    for f in findings
                ],
                indent=2,
            )
        )
    else:
        table = Table(title="Catalog audit")
        for column in ("kind", "source", "item", "evidence"):
            table.add_column(column)
        for f in findings:
            table.add_row(f.kind.value, f.source, f.item, f.evidence)
        console.print(table if findings else "[bold green]No findings.[/bold green]")
    if any(f.fails for f in findings):
        raise SystemExit(1)


@catalog.command("layout")
@click.option("--source", "sources", multiple=True, help="Limit to a source (repeatable).")
@click.option("--json", "as_json", is_flag=True, help="Print the findings as JSON.")
def catalog_layout(sources: tuple[str, ...], as_json: bool) -> None:
    """Check that the lake is still shaped for fast reads (offline; exit 1 on a failing finding).

    Reports many small files, zero-row files, parts that differ from the registered schema, tiny
    row groups, compacted files no record points at, and raw text files that are not gzipped.
    """
    import json as _json

    from baseballpy.layout_audit import audit_layout

    findings = audit_layout(LakeConfig(), sources)
    if as_json:
        click.echo(
            _json.dumps(
                [
                    {
                        "kind": f.kind.value,
                        "source": f.source,
                        "item": f.item,
                        "evidence": f.evidence,
                    }
                    for f in findings
                ],
                indent=2,
            )
        )
    else:
        table = Table(title="Lake layout")
        for column in ("kind", "source", "item", "evidence"):
            table.add_column(column, overflow="fold")
        for f in findings:
            table.add_row(f.kind.value, f.source, f.item, f.evidence)
        console.print(table if findings else "[bold green]Layout is clean.[/bold green]")
    if any(f.fails for f in findings):
        raise SystemExit(1)


@main.group()
def docs() -> None:
    """Generate the per-dataset column dictionaries in docs/sources/*.md."""
    pass


@docs.command("coverage")
@click.option("--docs-dir", type=click.Path(file_okay=False, path_type=Path), default=Path("docs"))
@click.option(
    "--write-baseline",
    is_flag=True,
    help="Raise docs/columns/coverage_baseline.json to the current counts (never lowers it).",
)
def docs_coverage(docs_dir: Path, write_baseline: bool) -> None:
    """Show how many columns of each source have a cited description."""
    import json as _json

    from baseballpy.docsgen import description_coverage

    coverage = description_coverage(docs_dir)
    table = Table(title="Column description coverage")
    for column in ("source", "described", "total", "percent"):
        table.add_column(column, justify="right" if column != "source" else "left")
    for source, (described, total) in sorted(coverage.items()):
        table.add_row(source, str(described), str(total), f"{100 * described / max(total, 1):.1f}%")
    console.print(table)
    if write_baseline:
        path = docs_dir / "columns" / "coverage_baseline.json"
        old: dict[str, int] = _json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        new = {s: max(old.get(s, 0), d) for s, (d, _) in coverage.items()}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            _json.dumps(new, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        console.print(f"Baseline written to [yellow]{path}[/yellow].")


@docs.command("generate")
@click.option("--docs-dir", type=click.Path(file_okay=False, path_type=Path), default=Path("docs"))
@click.option(
    "--check", is_flag=True, help="Fail (exit 1) if any page is stale instead of writing."
)
def docs_generate(docs_dir: Path, check: bool) -> None:
    """Render a column dictionary for every registered dataset between GENERATED markers."""
    changed = generate_docs(docs_dir, write=not check)
    changed[str(docs_dir / CLI_DOC_NAME)] = generate_cli_doc(main, docs_dir, write=not check)
    stale = [name for name, was in changed.items() if was]
    for name in stale:
        console.print(("[yellow]stale:[/yellow] " if check else "[green]updated:[/green] ") + name)
    if check and stale:
        raise SystemExit(1)
    if not stale:
        console.print("[green]docs are up to date[/green]")


@main.group()
def refs() -> None:
    """Show or update the pinned upstream commit SHAs (reproducible GitHub sources)."""
    pass


@refs.command("show")
def refs_show() -> None:
    """List the effective pinned ref of every GitHub-hosted source."""
    table = Table(title="Pinned source refs")
    table.add_column("Source", style="cyan")
    table.add_column("Repository")
    table.add_column("Ref", style="green")
    table.add_column("Env override", style="dim")
    for key in sorted(load_lock()):
        src = get_source_ref(key)
        table.add_row(key, src.repo, src.ref, ENV_OVERRIDES.get(key, ""))
    console.print(table)


@refs.command("update")
@click.option("--dry-run", is_flag=True, help="Resolve and print the latest SHAs without writing.")
def refs_update(dry_run: bool) -> None:
    """Resolve the latest commit SHA of each source (set GITHUB_TOKEN to avoid rate limits)."""
    changes = update_lock(dry_run=dry_run)
    table = Table(title="Source refs (dry run)" if dry_run else "Source refs")
    table.add_column("Source", style="cyan")
    table.add_column("Old", style="dim")
    table.add_column("New", style="green")
    table.add_column("Changed")
    for change in changes:
        table.add_row(
            change.key,
            change.old[:12],
            change.new[:12],
            "[yellow]yes[/yellow]" if change.changed else "-",
        )
    console.print(table)
    if any(c.changed for c in changes) and not dry_run:
        console.print(
            "Lock updated. Chunks fetched at an older ref are refreshed the next time they are requested."
        )


@main.group()
def audit() -> None:
    """Inspect and analyze pipeline execution logs, benchmarks, and audit telemetry."""
    pass


@audit.command("summary")
@click.option("--limit", "-n", type=int, default=15, help="Number of recent events to display")
@click.option("--source", "source", default=None, help="Only events of this source.")
@click.option(
    "--status", "status", default=None, help="Only events with this status (e.g. FAILURE)."
)
@click.option("--since", "since", default=None, help="Only events at or after this ISO date/time.")
def audit_summary(limit: int, source: str | None, status: str | None, since: str | None) -> None:
    """Display a formatted summary table of recent operations."""
    events = default_audit_logger.read_events(
        limit=limit, source=source, status=status, since=since
    )
    if not events:
        console.print(
            "[dim]No audit log records found at:[/dim]", str(default_audit_logger.log_path)
        )
        return

    table = Table(title=f"baseballpy Audit Log (Last {len(events)} Operations)", show_lines=False)
    table.add_column("Timestamp (UTC)", style="dim")
    table.add_column("Operation", style="cyan")
    table.add_column("Source", style="blue")
    table.add_column("Status")
    table.add_column("Records", justify="right", style="green")
    table.add_column("Duration (s)", justify="right")
    table.add_column("Throughput", justify="right", style="magenta")
    table.add_column("Cached", justify="center")

    for ev in events:
        status_style = (
            "[bold green]SUCCESS[/bold green]"
            if ev.status == "SUCCESS"
            else f"[bold red]{ev.status}[/bold red]"
        )
        cached_str = "[green]Y[/green]" if ev.cache_hit else "[dim]-[/dim]"
        throughput_str = f"{ev.throughput_rps:,.0f} r/s" if ev.throughput_rps > 0 else "-"
        table.add_row(
            ev.timestamp_utc[:19],
            ev.operation,
            ev.source,
            status_style,
            f"{ev.records_count:,}",
            f"{ev.duration_seconds:.2f}",
            throughput_str,
            cached_str,
        )

    console.print(table)


@audit.command("tail")
@click.option(
    "--limit", "-n", type=int, default=5, help="Number of recent events to inspect in detail"
)
@click.option("--source", "source", default=None, help="Only events of this source.")
@click.option(
    "--status", "status", default=None, help="Only events with this status (e.g. FAILURE)."
)
@click.option("--since", "since", default=None, help="Only events at or after this ISO date/time.")
def audit_tail(limit: int, source: str | None, status: str | None, since: str | None) -> None:
    """Print detailed telemetry records for the most recent operations."""
    events = default_audit_logger.read_events(
        limit=limit, source=source, status=status, since=since
    )
    if not events:
        console.print("[dim]No audit log records found.[/dim]")
        return

    for ev in events:
        status_color = "green" if ev.status == "SUCCESS" else "red"
        time_info = (
            f"started: {ev.started_at_utc[11:19]}Z -> completed: {ev.completed_at_utc[11:19]}Z"
            if ev.started_at_utc and ev.completed_at_utc
            else ev.timestamp_utc
        )
        console.print(
            f"[{status_color}][{ev.status[:3]}][/{status_color}] [bold]{ev.operation}[/bold] ({ev.source}) - {time_info}"
        )
        timing_detail = f"{ev.duration_seconds}s"
        if ev.download_seconds is not None:
            timing_detail += (
                f" (download: {ev.download_seconds}s, processing: {ev.processing_seconds or 0.0}s)"
            )
        console.print(
            f"   Status: {ev.status} | Records: {ev.records_count:,} | Duration: {timing_detail} | Cache Hit: {ev.cache_hit}"
        )
        if ev.endpoint:
            console.print(f"   Endpoint: [dim]{ev.endpoint}[/dim]")
        if ev.destination:
            console.print(f"   Destination: [dim]{ev.destination}[/dim]")
        if ev.error:
            console.print(f"   [bold red]Error:[/bold red] {ev.error}")
        console.print("")


@audit.command("stats")
def audit_stats() -> None:
    """Compute and display aggregate throughput, success rate, and cache hit metrics."""
    stats = default_audit_logger.get_stats()
    if stats["total_operations"] == 0:
        console.print("[dim]No audit records available to compute stats.[/dim]")
        return

    table = Table(title="baseballpy Pipeline Metrics & Telemetry", show_header=False)
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value", style="green")

    table.add_row("Total Operations", f"{stats['total_operations']:,}")
    table.add_row("Total Records Ingested", f"{stats['total_records']:,}")
    table.add_row("Pipeline Success Rate", f"{stats['success_rate'] * 100:.1f}%")
    table.add_row("Cache Hit Ratio", f"{stats['cache_hit_rate'] * 100:.1f}%")
    table.add_row("Average Duration", f"{stats['average_duration_seconds']:.2f} seconds")

    console.print(table)


@audit.command("speed")
@click.option("--since", "since", default=None, help="Only events at or after this ISO date/time.")
@click.option("--host", "host", default=None, help="Only requests to this host.")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def audit_speed(since: str | None, host: str | None, as_json: bool) -> None:
    """Check the real request speeds in the log against the caps; exit 1 when a cap was broken.

    Reads the ``http_request`` events (one per real network attempt) and the ingest jobs:
    requests per second, requests in flight, retries, failures and rows per second, next to the
    rate and in-flight caps the client enforces (``BASEBALLPY_RATE_*``, ADR 67).
    """
    import dataclasses
    import json

    from baseballpy.core.speed import host_speeds, source_speeds

    events = default_audit_logger.read_events(since=since)
    hosts = host_speeds(events, host=host)
    sources = source_speeds(events)
    if as_json:
        click.echo(
            json.dumps(
                {
                    "hosts": [dataclasses.asdict(h) for h in hosts],
                    "sources": [dataclasses.asdict(s) for s in sources],
                },
                indent=2,
            )
        )
    elif not hosts and not sources:
        console.print(
            "[dim]No http_request or ingest_job events in the audit log; nothing to check.[/dim]"
        )
    else:
        if hosts:
            table = Table(title="Requests per host")
            for name in (
                "Host", "Requests", "Retries", "Failed", "Mean/s", "Peak 1s", "60s avg/s", "Cap/s",
                "In flight", "Limit", "p50 s", "p95 s",
            ):  # fmt: skip
                table.add_column(name, justify="left" if name == "Host" else "right")
            for h in hosts:
                table.add_row(
                    h.host, f"{h.requests:,}", f"{h.retries:,}", f"{h.failures:,}",
                    f"{h.mean_rps:.2f}", f"{h.peak_rps_1s:.0f}", f"{h.sustained_rps_60s:.2f}",
                    f"{h.rate_cap:g}", str(h.peak_in_flight), str(h.in_flight_cap),
                    f"{h.p50_seconds:.2f}", f"{h.p95_seconds:.2f}",
                )  # fmt: skip
            console.print(table)
        if sources:
            table = Table(title="Rows per source (time any job ran)")
            for name in ("Source", "Jobs", "Failed", "Rows", "Busy s", "Rows/s"):
                table.add_column(name, justify="left" if name == "Source" else "right")
            for s in sources:
                table.add_row(
                    s.source, f"{s.jobs:,}", f"{s.failed_jobs:,}", f"{s.rows:,}",
                    f"{s.busy_seconds:,.0f}", f"{s.rows_per_second:,.0f}",
                )  # fmt: skip
            console.print(table)
        for h in hosts:
            for problem in h.problems:
                console.print(f"[bold red]{h.host}[/bold red] {problem}")
        if hosts and not any(h.problems for h in hosts):
            console.print("[green]Every host stayed inside its rate and in-flight caps.[/green]")
        if not hosts:
            console.print(
                "[dim]No http_request events: the rate and in-flight caps cannot be checked "
                "from this log (runs before ADR 67 did not record them).[/dim]"
            )
    if any(h.problems for h in hosts):
        raise SystemExit(1)


@audit.command("rotate")
@click.option(
    "--max-mb",
    type=int,
    default=100,
    help="Maximum uncompressed size in megabytes before rotation (default 100).",
)
@click.option(
    "--force",
    is_flag=True,
    help="Force rotation even if current file size is below threshold.",
)
def audit_rotate(max_mb: int, force: bool) -> None:
    """Rotate and gzip-compress the active audit log if exceeding threshold."""
    max_bytes = max_mb * 1024 * 1024
    rotated = default_audit_logger.rotate(max_bytes=max_bytes, force=force)
    if rotated:
        console.print(f"[bold green]Audit log rotated:[/bold green] {rotated}")
    else:
        current_size_mb = (
            default_audit_logger.log_path.stat().st_size / (1024 * 1024)
            if default_audit_logger.log_path.exists()
            else 0.0
        )
        console.print(
            f"[dim]Audit log ({current_size_mb:.2f} MB) is below threshold ({max_mb} MB). No rotation needed.[/dim]"
        )


register_commands(main, catalog)
register_backfill_command(main)
register_queue_command(main)
register_speed_command(main)
register_cache_commands(main)
register_export_command(main)
register_catalog_commands(catalog)
register_db_commands(db)
register_compact_command(main)
register_sample_command(main)
register_stream_command(main)
register_live_command(main)
register_record_command(main)
register_quarantine_commands(main)
register_agent_commands(main)
register_status_command(main)


if __name__ == "__main__":
    main()
