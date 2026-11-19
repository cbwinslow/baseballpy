"""Convert raw market websocket journals into atomic per-connection Parquet segments."""

import logging
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date as date_cls
from pathlib import Path

import pyarrow as pa

from baseballpy.core.atomic import atomic_write_parquet
from baseballpy.core.config import MARKET_WS_DIRNAME, LakeConfig, QuarantineConfig
from baseballpy.core.marketjournal import read_market_journal
from baseballpy.core.marketnormalize import MarketTable, market_tables_for, normalize
from baseballpy.core.quarantine import Quarantine

logger = logging.getLogger(__name__)

JOURNAL_SUFFIX = ".journal.zst"
SEGMENT_COMPRESSION = "zstd"
QUARANTINE_DATASET = "ws_messages"
#: records decoded into Python rows at one time; the rows of a chunk become compact Arrow columns at once
CHUNK_RECORDS = 20_000
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True, slots=True)
class ConvertReport:
    """Summary of converting one market journal file into Parquet segments."""

    journal: Path
    rows: dict[str, int]
    skipped: dict[str, int]
    rejected: int
    good_bytes: int
    torn_bytes: int
    error: str | None = None


def _remove_segment(path: Path) -> None:
    """Delete a stale segment; on Windows a reader (DuckDB, the scanner) may hold it for a moment, so retry ~2 s."""
    for _ in range(40):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.05)
    raise PermissionError(f"{path} is in use by another process")


def _connection_id_for(journal: Path) -> str:
    """Extract the connection identifier from ``<connection_id>.journal.zst``."""
    name = journal.name
    if name.endswith(JOURNAL_SUFFIX):
        return name[: -len(JOURNAL_SUFFIX)]
    return journal.stem


def _quarantine_item(payload: bytes) -> str | bytes:
    """Decode UTF-8 bytes for readable dead letters, keeping raw bytes otherwise."""
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload


def _segment_path(lake: LakeConfig, source: str, table_name: str, connection_id: str) -> Path:
    """Return ``processed/<source>/<table_name>/part-<connection_id>.parquet``."""
    return lake.processed_dir(source, table_name) / f"part-{connection_id}.parquet"


def convert_journal(
    lake: LakeConfig,
    journal: Path,
    tables: Sequence[MarketTable],
    *,
    quarantine: Quarantine | None = None,
) -> ConvertReport:
    """Convert one raw market journal into one atomic Parquet segment per populated table.

    Each table with rows writes ``processed/<source>/<table.name>/part-<connection_id>.parquet``
    atomically, replacing any previous version so re-runs while a journal is still open never
    double count. Tables with zero rows never create folders and remove any stale segment for
    ``connection_id``.
    """
    records, good_bytes = read_market_journal(journal)
    torn_bytes = max(0, journal.stat().st_size - good_bytes)
    connection_id = _connection_id_for(journal)

    sources = {table.source for table in tables}
    if len(sources) > 1:
        raise ValueError(f"convert_journal takes the tables of one source, got {sorted(sources)}")
    source = next(iter(sources), "market_ws")
    active_quarantine = quarantine or Quarantine(
        QuarantineConfig(base_dir=lake.home, quarantine_dir_override=lake.quarantine_root)
    )

    rejected_items: list[str | bytes] = []
    reasons: list[str] = []

    def _reject(payload: bytes, reason: str) -> None:
        rejected_items.append(_quarantine_item(payload))
        reasons.append(reason)

    # chunks keep the Python-row buffers small; the finished chunks are compact Arrow tables
    parts: dict[str, list[pa.Table]] = {}
    counts: Counter[str] = Counter()
    for start in range(0, max(len(records), 1), CHUNK_RECORDS):
        chunk_tables, chunk_counts = normalize(
            tables, records[start : start + CHUNK_RECORDS], connection_id, reject=_reject
        )
        counts.update(chunk_counts)
        for name, table in chunk_tables.items():
            parts.setdefault(name, []).append(table)
    rejected = int(counts.pop("rejected", 0))
    if rejected_items:  # one dead-letter file per journal and run, not one per bad frame
        active_quarantine.write(
            source,
            QUARANTINE_DATASET,
            rejected_items,
            "; ".join(sorted(set(reasons)))[:500],
            {
                "connection_id": connection_id,
                "journal": str(journal),
                "frames": len(rejected_items),
            },
        )
    rows: dict[str, int] = {}

    for table_name, chunks in parts.items():
        table = pa.concat_tables(chunks)
        seg_path = _segment_path(lake, source, table_name, connection_id)
        if table.num_rows > 0:
            atomic_write_parquet(table, seg_path, compression=SEGMENT_COMPRESSION)
            rows[table_name] = int(table.num_rows)
        elif seg_path.exists():
            _remove_segment(seg_path)

    return ConvertReport(
        journal=journal,
        rows=rows,
        skipped=dict(counts),
        rejected=rejected,
        good_bytes=good_bytes,
        torn_bytes=torn_bytes,
    )


def _validate_date(date_str: str) -> str:
    """Validate an ISO ``YYYY-MM-DD`` UTC date folder name."""
    if not _DATE_RE.fullmatch(date_str):
        raise ValueError(f"invalid UTC date {date_str!r}; expected YYYY-MM-DD")
    date_cls.fromisoformat(date_str)
    return date_str


def convert_all(
    lake: LakeConfig,
    source: str,
    *,
    date: str | None = None,
    quarantine: Quarantine | None = None,
) -> list[ConvertReport]:
    """Convert all market journals of ``source`` (optionally one UTC ``date``) in sorted order.

    An unreadable or failing journal produces a :class:`ConvertReport` with ``error`` set and
    never stops remaining journals from converting.
    """
    from baseballpy.sources import catalog

    catalog.register_all()
    tables = market_tables_for(source)
    if not tables:
        raise ValueError(f"no market tables registered for source {source!r}")

    ws_root = lake.raw_root / source / MARKET_WS_DIRNAME
    if date is not None:
        folder = ws_root / _validate_date(date)
        if not folder.is_dir():
            return []
        journals = sorted(p for p in folder.glob(f"*{JOURNAL_SUFFIX}") if p.is_file())
    else:
        if not ws_root.is_dir():
            return []
        journals = sorted(p for p in ws_root.rglob(f"*{JOURNAL_SUFFIX}") if p.is_file())

    reports: list[ConvertReport] = []
    for journal in journals:
        try:
            reports.append(convert_journal(lake, journal, tables, quarantine=quarantine))
        except (OSError, ValueError, pa.ArrowException, RuntimeError) as exc:
            logger.warning("failed to convert market journal %s: %s", journal, exc)
            reports.append(
                ConvertReport(
                    journal=journal,
                    rows={},
                    skipped={},
                    rejected=0,
                    good_bytes=0,
                    torn_bytes=0,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
    return reports


__all__ = [
    "JOURNAL_SUFFIX",
    "QUARANTINE_DATASET",
    "SEGMENT_COMPRESSION",
    "ConvertReport",
    "convert_all",
    "convert_journal",
]
