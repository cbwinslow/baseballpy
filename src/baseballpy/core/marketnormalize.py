"""Generic declarative normalizer turning market websocket journal records into Arrow tables.

Keeps Extract / Parse / Sink decoupled: :mod:`baseballpy.core.marketnormalize` depends only on
:class:`~baseballpy.core.marketjournal.MarketRecord` and PyArrow (no network, no ``websockets``,
no DuckDB). Source packages declare :class:`MarketTable` definitions and register them via
:func:`register_market_table`.
"""

import json
import math
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import msgspec
import pyarrow as pa

from baseballpy.core.marketjournal import MarketRecord

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_I32_MIN = -(1 << 31)
_I32_MAX = (1 << 31) - 1
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
_PONG_BYTES = b"PONG"
_TRUE_STRINGS = frozenset({"true"})
_FALSE_STRINGS = frozenset({"false"})

#: Common key columns for every market websocket table.
MARKET_TABLE_KEYS: tuple[str, ...] = ("connection_id", "conn_seq", "row_index")


class _EmptyCell(Exception):
    """A number sent as an empty string: the provider's way of saying "no value" (a null cell, not an error)."""


class _RowCoercionError(ValueError):
    """Internal error identifying the offending column when a frame fails coercion."""

    def __init__(self, column: str, detail: str) -> None:
        super().__init__(f"column {column!r}: {detail}")
        self.column = column
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Column:
    """Declarative mapping from a JSON frame (or record metadata) to one typed Arrow column."""

    name: str
    type: pa.DataType
    path: tuple[str, ...]
    alternates: tuple[tuple[str, ...], ...] = ()
    value_map: tuple[tuple[Any, Any], ...] = ()
    channel_values: tuple[tuple[str, Any], ...] = ()
    record_attr: str | None = None


@dataclass(frozen=True, slots=True)
class MarketTable:
    """Declarative specification of one typed Parquet table derived from market journals."""

    source: str
    name: str
    channel: str
    selector: Callable[[Mapping[str, Any]], bool]
    columns: tuple[Column, ...]
    fan_out: tuple[str, ...] | None = None
    provider_ts: tuple[str, ...] = ()
    kind: str = "message"
    extra_channels: tuple[str, ...] = ()
    channel_selectors: tuple[tuple[str, Callable[[Mapping[str, Any]], bool]], ...] = ()
    discriminants: tuple[tuple[str, ...], ...] = ()


MARKET_TABLES: dict[tuple[str, str], MarketTable] = {}


def register_market_table(table: MarketTable) -> MarketTable:
    """Register ``table`` in :data:`MARKET_TABLES`; identical re-registration is a no-op."""
    key = (table.source, table.name)
    existing = MARKET_TABLES.get(key)
    if existing is not None:
        if existing == table:
            return existing
        raise ValueError(f"market table {key} already registered with a different definition")
    MARKET_TABLES[key] = table
    return table


def market_tables_for(source: str) -> tuple[MarketTable, ...]:
    """Return all registered :class:`MarketTable` definitions for ``source`` in deterministic order."""
    return tuple(
        MARKET_TABLES[key] for key in sorted(MARKET_TABLES) if MARKET_TABLES[key].source == source
    )


def make_gap_table(source: str) -> MarketTable:
    """Build the standard ``<source>.ws_gaps`` table definition for journal gap markers."""
    return MarketTable(
        source=source,
        name="ws_gaps",
        channel="*",
        kind="gap",
        selector=lambda _frame: True,
        columns=(
            Column("reason", pa.string(), ("reason",)),
            Column("previous_connection_id", pa.string(), ("previous_connection_id",)),
            Column("before_us", pa.int64(), ("before_us",)),
            Column("after_us", pa.int64(), ("after_us",)),
            Column("channel", pa.string(), (), record_attr="channel"),
        ),
        fan_out=None,
        provider_ts=(),
    )


def schema_for(table: MarketTable) -> pa.Schema:
    """Return the canonical PyArrow schema for ``table``."""
    fields: list[pa.Field] = [
        pa.field("arrival_us", pa.timestamp("us", tz="UTC")),
        pa.field("connection_id", pa.string()),
        pa.field("conn_seq", pa.int64()),
        pa.field("provider_ts_ms", pa.int64()),
        pa.field("row_index", pa.int32()),
    ]
    fields.extend(pa.field(col.name, col.type) for col in table.columns)
    fields.append(pa.field("_extras", pa.string()))
    return pa.schema(fields)


def _lookup_path(obj: Mapping[str, Any], path: tuple[str, ...]) -> tuple[bool, Any]:
    """Resolve ``path`` inside nested mappings; returns ``(found, value)``."""
    if not path:
        return False, None
    current: Any = obj
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return False, None
        current = current[key]
    return True, current


def _coerce_bool(raw: Any, column_name: str) -> bool:
    """Coerce JSON boolean or ``'true'``/``'false'`` text to ``bool``."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in _TRUE_STRINGS:
            return True
        if lowered in _FALSE_STRINGS:
            return False
    raise _RowCoercionError(column_name, f"cannot coerce {raw!r} to bool")


def _coerce_int(raw: Any, target: pa.DataType, column_name: str) -> int:
    """Coerce JSON int or integer string (never bool or float) to bounded integer."""
    if isinstance(raw, bool):
        raise _RowCoercionError(column_name, f"cannot coerce bool {raw!r} to {target}")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise _EmptyCell
        try:
            val = int(text, 10)
        except ValueError as exc:
            raise _RowCoercionError(column_name, f"cannot coerce {raw!r} to {target}") from exc
    else:
        raise _RowCoercionError(
            column_name, f"cannot coerce {type(raw).__name__} {raw!r} to {target}"
        )

    low, high = (_I32_MIN, _I32_MAX) if pa.types.is_int32(target) else (_I64_MIN, _I64_MAX)
    if val < low or val > high:
        raise _RowCoercionError(column_name, f"integer {val} out of range for {target}")
    return val


def _coerce_float(raw: Any, column_name: str) -> float:
    """Coerce JSON int/float or finite decimal string (never bool) to ``float64``."""
    if isinstance(raw, bool):
        raise _RowCoercionError(column_name, f"cannot coerce bool {raw!r} to float64")
    if isinstance(raw, int | float):
        val = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise _EmptyCell
        try:
            val = float(text)
        except ValueError as exc:
            raise _RowCoercionError(column_name, f"cannot coerce {raw!r} to float64") from exc
    else:
        raise _RowCoercionError(
            column_name, f"cannot coerce {type(raw).__name__} {raw!r} to float64"
        )
    if not math.isfinite(val):
        raise _RowCoercionError(column_name, f"non-finite float {raw!r} is not allowed")
    return val


def _coerce_value(raw: Any, target: pa.DataType, column_name: str) -> Any:
    """Coerce ``raw`` to Python representation compatible with ``target`` or raise ``_RowCoercionError``."""
    if raw is None:
        return None
    if pa.types.is_string(target):
        if not isinstance(raw, str):
            raise _RowCoercionError(
                column_name, f"cannot coerce {type(raw).__name__} {raw!r} to string"
            )
        return raw
    if pa.types.is_boolean(target):
        return _coerce_bool(raw, column_name)
    try:
        if pa.types.is_integer(target):
            return _coerce_int(raw, target, column_name)
        if pa.types.is_floating(target):
            return _coerce_float(raw, column_name)
    except _EmptyCell:
        return None
    if isinstance(target, pa.ListType) and isinstance(target.value_type, pa.StructType):
        return _coerce_struct_list(raw, target.value_type, column_name)
    if isinstance(target, pa.ListType) and pa.types.is_string(target.value_type):
        return _coerce_string_list(raw, column_name)
    raise _RowCoercionError(column_name, f"unsupported column type {target}")


def _coerce_string_list(raw: Any, column_name: str) -> list[str]:
    """Coerce a JSON list of strings (token ids, outcome names, tags) into a list of text values."""
    if not isinstance(raw, list):
        raise _RowCoercionError(
            column_name, f"expected list for {column_name}, got {type(raw).__name__}"
        )
    for element in raw:
        if not isinstance(element, str):
            raise _RowCoercionError(
                column_name,
                f"expected string element in {column_name}, got {type(element).__name__}",
            )
    return list(raw)


def _coerce_struct_list(
    raw: Any, struct_type: pa.StructType, column_name: str
) -> list[dict[str, Any]]:
    """Coerce a JSON list of mappings into a list of typed struct dicts."""
    if not isinstance(raw, list):
        raise _RowCoercionError(
            column_name, f"expected list for {column_name}, got {type(raw).__name__}"
        )
    out: list[dict[str, Any]] = []
    for element in raw:
        if not isinstance(element, Mapping):
            raise _RowCoercionError(
                column_name,
                f"expected mapping element in {column_name}, got {type(element).__name__}",
            )
        out.append(
            {
                field.name: _coerce_value(element.get(field.name), field.type, column_name)
                for field in struct_type
            }
        )
    return out


def _prune_paths(obj: Mapping[str, Any], paths: Iterable[tuple[str, ...]]) -> dict[str, Any]:
    """Return a copy of ``obj`` with all leaf ``paths`` removed, omitting emptied sub-dicts."""
    tree: dict[str, list[tuple[str, ...]]] = {}
    leaf_keys: set[str] = set()
    for path in paths:
        if not path:
            continue
        if len(path) == 1:
            leaf_keys.add(path[0])
        else:
            tree.setdefault(path[0], []).append(path[1:])

    remainder: dict[str, Any] = {}
    for key, value in obj.items():
        if key in leaf_keys:
            continue
        if key in tree and isinstance(value, Mapping):
            sub = _prune_paths(value, tree[key])
            if sub:
                remainder[key] = sub
        else:
            remainder[key] = value
    return remainder


def _merge_extras(parent_rem: dict[str, Any], item_rem: dict[str, Any]) -> str | None:
    """Combine parent and item remainders into deterministic compact JSON, or ``None`` if empty."""
    if not parent_rem and not item_rem:
        return None
    merged = dict(parent_rem)
    for key, value in item_rem.items():
        if key in merged and merged[key] != value:
            merged[f"parent.{key}"] = merged[key]
        merged[key] = value
    return json.dumps(merged, sort_keys=True, separators=(",", ":"))


def _resolve_column(
    col: Column,
    record: MarketRecord,
    primary: Mapping[str, Any],
    fallback: Mapping[str, Any] | None,
) -> tuple[Any, tuple[str, ...] | None, bool]:
    """Resolve one column's raw value, returning ``(value, matched_path, from_primary)``."""
    if col.record_attr is not None:
        return getattr(record, col.record_attr), None, False
    if col.channel_values:
        mapping = dict(col.channel_values)
        return mapping.get(record.channel), None, False

    candidates = (col.path, *col.alternates) if col.path else col.alternates
    for path in candidates:
        found, raw = _lookup_path(primary, path)
        if found:
            return raw, path, True
    if fallback is not None:
        for path in candidates:
            found, raw = _lookup_path(fallback, path)
            if found:
                return raw, path, False
    return None, None, False


def _build_row(
    table: MarketTable,
    record: MarketRecord,
    connection_id: str,
    row_index: int,
    primary: Mapping[str, Any],
    parent: Mapping[str, Any] | None,
    *,
    extra_parent_paths: Iterable[tuple[str, ...]] = (),
) -> dict[str, Any]:
    """Build and type-coerce one output row dictionary for ``table``."""
    arrival_dt = _EPOCH + timedelta(microseconds=record.arrival_us)
    primary_consumed: list[tuple[str, ...]] = []
    parent_consumed: list[tuple[str, ...]] = [*table.discriminants, *extra_parent_paths]

    if parent is None:
        primary_consumed.extend(table.discriminants)

    ts_raw, ts_path, ts_from_primary = (None, None, False)
    if table.provider_ts:
        if parent is None:
            found, ts_raw = _lookup_path(primary, table.provider_ts)
            if found:
                ts_path = table.provider_ts
                ts_from_primary = True
        else:
            found_item, ts_raw = _lookup_path(primary, table.provider_ts)
            if found_item:
                ts_path = table.provider_ts
                ts_from_primary = True
            else:
                found_parent, ts_raw = _lookup_path(parent, table.provider_ts)
                if found_parent:
                    ts_path = table.provider_ts
                    ts_from_primary = False
    if ts_path is not None:
        (primary_consumed if ts_from_primary else parent_consumed).append(ts_path)
    provider_ts_ms = _coerce_value(ts_raw, pa.int64(), "provider_ts_ms")

    row: dict[str, Any] = {
        "arrival_us": arrival_dt,
        "connection_id": connection_id,
        "conn_seq": record.conn_seq,
        "provider_ts_ms": provider_ts_ms,
        "row_index": row_index,
    }

    value_maps = {col.name: dict(col.value_map) for col in table.columns if col.value_map}
    for col in table.columns:
        raw, matched_path, from_primary = _resolve_column(col, record, primary, parent)
        if matched_path is not None:
            (primary_consumed if from_primary else parent_consumed).append(matched_path)
        if col.name in value_maps and raw in value_maps[col.name]:
            raw = value_maps[col.name][raw]
        row[col.name] = _coerce_value(raw, col.type, col.name)

    if parent is None:
        extras = _merge_extras({}, _prune_paths(primary, primary_consumed))
    else:
        parent_rem = _prune_paths(parent, parent_consumed)
        item_rem = _prune_paths(primary, primary_consumed)
        extras = _merge_extras(parent_rem, item_rem)
    row["_extras"] = extras
    return row


def _table_matches(table: MarketTable, record: MarketRecord, frame: Mapping[str, Any]) -> bool:
    """Return ``True`` when ``table`` handles ``record`` and its selector accepts ``frame``."""
    if record.kind != table.kind:
        return False
    if (
        table.channel != "*"
        and record.channel != table.channel
        and record.channel not in table.extra_channels
    ):
        return False
    selector = dict(table.channel_selectors).get(record.channel, table.selector)
    return bool(selector(frame))


def _rows_for_frame(
    table: MarketTable,
    record: MarketRecord,
    connection_id: str,
    frame: Mapping[str, Any],
    base_index: int,
) -> tuple[list[dict[str, Any]], bool]:
    """Extract staged rows for one matched ``frame``; returns ``(rows, empty_fan_out)``."""
    if table.fan_out is None:
        return [_build_row(table, record, connection_id, base_index, frame, None)], False

    found, items = _lookup_path(frame, table.fan_out)
    if not found or items is None:
        return [], True
    if not isinstance(items, list):
        raise _RowCoercionError(
            ".".join(table.fan_out),
            f"fan-out field must be a list, got {type(items).__name__}",
        )
    if not items:
        return [], True

    rows: list[dict[str, Any]] = []
    for item_idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise _RowCoercionError(
                ".".join(table.fan_out),
                f"fan-out item must be an object, got {type(item).__name__}",
            )
        rows.append(
            _build_row(
                table,
                record,
                connection_id,
                base_index + item_idx,
                item,
                frame,
                extra_parent_paths=(table.fan_out,),
            )
        )
    return rows, False


def _decode_record(record: MarketRecord) -> list[Mapping[str, Any]] | str:
    """Decode one record payload into frame objects, or return an error reason string."""
    try:
        decoded = msgspec.json.decode(record.payload)
    except (msgspec.DecodeError, TypeError):
        return "invalid JSON payload"

    if record.kind == "gap":
        if not isinstance(decoded, Mapping):
            return f"gap payload must be a JSON object, got {type(decoded).__name__}"
        return [decoded]

    if isinstance(decoded, Mapping):
        return [decoded]
    if isinstance(decoded, list):
        if not all(isinstance(item, Mapping) for item in decoded):
            return "frame list items must be JSON objects"
        return list(decoded)
    return f"frame must be a JSON object or list of objects, got {type(decoded).__name__}"


def _process_record(
    record: MarketRecord,
    tables: Sequence[MarketTable],
    connection_id: str,
    buffers: dict[str, list[dict[str, Any]]],
    counts: Counter[str],
    reject: Callable[[bytes, str], None] | None,
) -> None:
    """Validate, match, and stage rows for one :class:`MarketRecord`."""
    if record.kind == "header":
        counts["header"] += 1
        return
    if record.direction == "send":
        counts["send"] += 1
        return
    if record.kind not in ("message", "gap"):
        counts[f"unknown_kind:{record.kind}"] += 1
        return
    if record.kind == "message" and record.payload == _PONG_BYTES:
        counts["pong"] += 1
        return

    frames_or_err = _decode_record(record)
    if isinstance(frames_or_err, str):
        if reject is not None:
            reject(record.payload, frames_or_err)
        counts["rejected"] += 1
        return
    if not frames_or_err:
        counts["empty_list"] += 1
        return

    staged: list[tuple[str, list[dict[str, Any]]]] = []
    any_matched = False
    empty_fan_out = False
    failed: str | None = None
    emitted: dict[
        str, int
    ] = {}  # rows already made per table for THIS record: keeps row_index unique in list frames
    for frame in frames_or_err:
        # one bad item of a list frame must not cost the good items next to it
        try:
            for table in tables:
                if not _table_matches(table, record, frame):
                    continue
                any_matched = True
                rows, is_empty = _rows_for_frame(
                    table, record, connection_id, frame, emitted.get(table.name, 0)
                )
                if is_empty:
                    empty_fan_out = True
                elif rows:
                    staged.append((table.name, rows))
                    emitted[table.name] = emitted.get(table.name, 0) + len(rows)
        except _RowCoercionError as exc:
            failed = failed or str(exc)
        except (
            TypeError,
            OverflowError,
        ) as exc:  # odd JSON shapes (unhashable type, huge number): a bad frame, never a crash
            failed = failed or f"{type(exc).__name__}: {exc}"
    if failed is not None:
        if reject is not None:
            reject(record.payload, failed)
        counts["rejected"] += 1

    if not any_matched and failed is None:
        counts["unmatched"] += 1
        return
    if not staged and empty_fan_out:
        counts["empty_fan_out"] += 1
        return
    for name, rows in staged:
        buffers[name].extend(rows)


def normalize(
    tables: Sequence[MarketTable],
    records: Iterable[MarketRecord],
    connection_id: str,
    *,
    reject: Callable[[bytes, str], None] | None = None,
) -> tuple[dict[str, pa.Table], Counter[str]]:
    """Normalize ``records`` into typed PyArrow tables according to ``tables``.

    Returns ``(tables_by_name, counts)`` where ``counts`` tallies skipped records by reason and
    ``"rejected"`` frames sent to ``reject``. Normalization is pure and deterministic: identical
    records produce identical PyArrow tables and serialized Parquet bytes.
    """
    schemas: dict[str, pa.Schema] = {}
    buffers: dict[str, list[dict[str, Any]]] = {}
    for table in tables:
        schema = schema_for(table)
        existing = schemas.get(table.name)
        if existing is not None:
            if not existing.equals(schema):
                raise ValueError(
                    f"duplicate MarketTable name {table.name!r} with differing schemas"
                )
        else:
            schemas[table.name] = schema
            buffers[table.name] = []

    counts: Counter[str] = Counter()
    for record in records:
        _process_record(record, tables, connection_id, buffers, counts, reject)

    out = {
        name: (
            schemas[name].empty_table()
            if not buffers[name]
            else pa.Table.from_pylist(buffers[name], schema=schemas[name])
        )
        for name in schemas
    }
    return out, counts


__all__ = [
    "MARKET_TABLES",
    "MARKET_TABLE_KEYS",
    "Column",
    "MarketTable",
    "make_gap_table",
    "market_tables_for",
    "normalize",
    "register_market_table",
    "schema_for",
]
