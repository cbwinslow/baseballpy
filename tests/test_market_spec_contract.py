"""The official websocket specs are the contract (ADR 150, market-recorder 5.4).

``tests/fixtures/market_ws/asyncapi_fields.json`` holds the leaf field names of the Kalshi and Polymarket AsyncAPI
messages we record. Every one of them must be a typed column of the matching table or be listed below as kept in
``_extras`` on purpose, so a field the provider adds (a new spec file) or one we forgot fails here instead of
disappearing quietly. The second half checks the new event tables against real and official example frames.
"""

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from baseballpy.core.marketjournal import MarketRecord
from baseballpy.core.marketnormalize import MarketTable, normalize
from baseballpy.sources.kalshi.ws import kalshi_sequence
from baseballpy.sources.kalshi.ws_tables import KALSHI_WS_TABLES
from baseballpy.sources.polymarket.ws_tables import POLYMARKET_WS_TABLES

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "market_ws"
_SPEC = json.loads((_FIXTURES / "asyncapi_fields.json").read_text(encoding="utf-8"))

#: (source, table) -> spec messages whose frames the table holds
_TABLE_MESSAGES: dict[tuple[str, str], tuple[str, ...]] = {
    ("kalshi", "ws_ticker"): ("ticker",),
    ("kalshi", "ws_trades"): ("trade",),
    ("kalshi", "ws_book_events"): ("orderbookSnapshot", "orderbookDelta"),
    ("kalshi", "ws_market_lifecycle"): ("marketLifecycleV2",),
    ("kalshi", "ws_event_lifecycle"): ("eventLifecycle",),
    ("kalshi", "ws_milestones"): ("milestoneUpdated",),
    ("kalshi", "ws_event_fees"): ("eventFeeUpdate",),
    ("polymarket", "ws_price_changes"): ("priceChange",),
    ("polymarket", "ws_last_trades"): ("lastTradePrice",),
    ("polymarket", "ws_book_snapshots"): ("book",),
    ("polymarket", "ws_best_bid_ask"): ("bestBidAsk",),
    ("polymarket", "ws_tick_size_changes"): ("tickSizeChange",),
    ("polymarket", "ws_new_markets"): ("newMarket",),
    ("polymarket", "ws_market_resolved"): ("marketResolved",),
}

#: spec fields kept in ``_extras`` on purpose (a path also covers everything below it)
_KEPT_IN_EXTRAS: dict[tuple[str, str], dict[str, str]] = {
    ("kalshi", "ws_ticker"): {
        "msg.ts": "the same time in seconds; the millisecond stamp is the provider time"
    },
    ("kalshi", "ws_trades"): {
        "msg.ts": "the same time in seconds; the millisecond stamp is the provider time"
    },
    ("kalshi", "ws_book_events"): {
        "id": "id of the command that asked for the snapshot",
        "msg.yes_dollars_fp": "snapshot level list, until a real non-empty snapshot is a fixture",
        "msg.no_dollars_fp": "snapshot level list, until a real non-empty snapshot is a fixture",
        "msg.client_order_id": "our own orders only; empty for a public subscriber",
        "msg.subaccount": "our own orders only; empty for a public subscriber",
    },
    ("kalshi", "ws_market_lifecycle"): {
        "msg.additional_metadata": "nested market description, kept whole",
        "msg.price_level_structure": "price-step structure name",
        "msg.price_ranges": "list of price ranges, kept whole",
    },
    ("kalshi", "ws_milestones"): {
        "msg.milestone": "the spec leaves the object open; its known fields are columns, the rest is kept"
    },
}


def _covered(table: MarketTable) -> set[str]:
    """Spec leaf names a table types exactly: a column covers its own path (and the fields of a list of structs)."""
    prefix = "".join(f"{part}[]." for part in (table.fan_out or ()))
    covered: set[str] = set()
    for column in table.columns:
        if not column.path:
            continue
        name = ".".join(column.path)
        covered |= {name, prefix + name}
        value_type = column.type
        if isinstance(value_type, pa.ListType) and isinstance(value_type.value_type, pa.StructType):
            # only the struct fields are typed: any other key inside the list would be dropped, so it must fail
            covered |= {f"{name}[].{field.name}" for field in value_type.value_type}
            covered.discard(name)
            covered.discard(prefix + name)
    covered |= {".".join(path) for path in table.discriminants}
    if table.provider_ts:
        covered |= {".".join(table.provider_ts), prefix + ".".join(table.provider_ts)}
    return covered


def _is_covered(field: str, covered: set[str], *, whole: bool = False) -> bool:
    """Exact match; ``whole`` (the kept-in-extras list) also covers everything below a path."""
    if field in covered:
        return True
    return whole and any(field.startswith((path + ".", path + "[].")) for path in covered)


_ALL_TABLES = {(t.source, t.name): t for t in (*KALSHI_WS_TABLES, *POLYMARKET_WS_TABLES)}


@pytest.mark.parametrize(("key", "messages"), sorted(_TABLE_MESSAGES.items()))
def test_every_spec_field_is_a_column_or_kept_in_extras_on_purpose(
    key: tuple[str, str], messages: tuple[str, ...]
) -> None:
    table = _ALL_TABLES[key]
    covered = _covered(table)
    kept = _KEPT_IN_EXTRAS.get(key, {})
    spec_fields = {field for message in messages for field in _SPEC[key[0]]["messages"][message]}
    missing = sorted(
        field
        for field in spec_fields
        if not _is_covered(field, covered) and not _is_covered(field, set(kept), whole=True)
    )
    assert not missing, f"{key}: spec fields neither typed nor listed as kept in _extras: {missing}"
    # the allow-list must not rot: each entry is still a field of the spec
    stale = sorted(
        path
        for path in kept
        if not any(_is_covered(f, {path}, whole=True) for f in spec_fields)
        or all(_is_covered(f, covered) for f in spec_fields if _is_covered(f, {path}, whole=True))
    )
    assert not stale, (
        f"{key}: allow-list entries gone from the spec or now typed as columns: {stale}"
    )


def test_every_table_with_a_spec_message_is_in_the_map() -> None:
    from_spec = {key for key in _ALL_TABLES if key[1] not in {"ws_sports", "ws_gaps"}}
    assert from_spec == set(_TABLE_MESSAGES), (
        "a new ws_* table needs its spec message in _TABLE_MESSAGES"
    )


# ----------------------------------------------------------------------------- new event tables


def _custom_frames() -> dict[str, dict[str, Any]]:
    frames: dict[str, dict[str, Any]] = {}
    for line in (
        (_FIXTURES / "polymarket_custom_examples.jsonl").read_text(encoding="utf-8").splitlines()
    ):
        item = json.loads(line)
        frames[item["event_type"]] = item["frame"]
    return frames


def _record(channel: str, frame: dict[str, Any], seq: int = 1) -> MarketRecord:
    return MarketRecord(
        kind="message",
        arrival_us=1_795_123_700_000_000 + seq,
        conn_seq=seq,
        direction="recv",
        channel=channel,
        payload=json.dumps(frame, separators=(",", ":")).encode("utf-8"),
    )


def _rows(
    source_tables: tuple[MarketTable, ...], table: str, records: list[MarketRecord]
) -> list[dict[str, Any]]:
    rejected: list[str] = []
    tables, counts = normalize(
        source_tables,
        records,
        "1795123700000000-test",
        reject=lambda _p, reason: rejected.append(reason),
    )
    assert not rejected, rejected
    assert counts.get("rejected", 0) == 0
    return tables[table].to_pylist() if table in tables else []


def test_best_bid_ask_row_has_typed_prices_and_the_provider_time() -> None:
    frames = _custom_frames()
    rows = _rows(
        POLYMARKET_WS_TABLES, "ws_best_bid_ask", [_record("market", frames["best_bid_ask"])]
    )
    assert len(rows) == 1
    row = rows[0]
    assert (row["best_bid"], row["best_ask"], row["spread"]) == (0.01, 0.81, 0.8)
    assert row["provider_ts_ms"] == 1795123681676
    assert row["asset_id"].startswith("8066531503551959") and row["market"].startswith("0xc10ba30f")
    assert row["_extras"] is None  # nothing else in the frame is lost or left over


def test_tick_size_change_and_market_resolved_from_the_official_examples() -> None:
    frames = _custom_frames()
    ticks = _rows(
        POLYMARKET_WS_TABLES,
        "ws_tick_size_changes",
        [_record("market", frames["tick_size_change"])],
    )
    assert [(r["old_tick_size"], r["new_tick_size"]) for r in ticks] == [(0.01, 0.001)]
    resolved = _rows(
        POLYMARKET_WS_TABLES, "ws_market_resolved", [_record("market", frames["market_resolved"])]
    )
    assert len(resolved) == 1
    assert resolved[0]["winning_outcome"] == "Yes"
    assert resolved[0]["winning_asset_id"].startswith("7604307375665367")
    assert len(resolved[0]["asset_ids"]) == 2 and resolved[0]["tags"] == ["stocks"]
    assert resolved[0]["provider_ts_ms"] == 1766790415550


def test_new_market_keeps_lists_flags_and_the_fee_schedule() -> None:
    frames = _custom_frames()
    rows = _rows(POLYMARKET_WS_TABLES, "ws_new_markets", [_record("market", frames["new_market"])])
    assert len(rows) == 1
    row = rows[0]
    assert (
        row["outcomes"] == ["Up", "Down"]
        and len(row["clob_token_ids"]) == 2
        and len(row["asset_ids"]) == 2
    )
    assert row["active"] is False and row["fees_enabled"] is True
    assert row["taker_base_fee"] == 1000.0 and row["order_price_min_tick_size"] == 0.01
    assert row["line"] is None  # the empty string the provider sends is a null, not a rejection
    assert row["event_title"] is not None and row["event_id"] == "1427292"
    assert row["provider_ts_ms"] == 1795123680673
    assert "fee_schedule" in json.loads(
        row["_extras"]
    )  # the one nested field without a column is kept


def test_a_list_cell_with_a_non_string_element_rejects_the_frame() -> None:
    frame = dict(_custom_frames()["market_resolved"], assets_ids=["a", 2])
    rejected: list[str] = []
    tables, counts = normalize(
        POLYMARKET_WS_TABLES,
        [_record("market", frame)],
        "c",
        reject=lambda _p, reason: rejected.append(reason),
    )
    assert tables["ws_market_resolved"].num_rows == 0 and counts["rejected"] == 1
    assert rejected and "asset_ids" in rejected[0]  # the reason names the column


def _lifecycle_frames() -> dict[str, dict[str, Any]]:
    frames: dict[str, dict[str, Any]] = {}
    for line in (
        (_FIXTURES / "kalshi_lifecycle_examples.jsonl").read_text(encoding="utf-8").splitlines()
    ):
        item = json.loads(line)
        frames[item["event_type"]] = item["frame"]
    return frames


def test_kalshi_lifecycle_rows_from_real_frames() -> None:
    frames = _lifecycle_frames()
    records = [
        _record("lifecycle", frame, seq) for seq, frame in enumerate(frames.values(), start=1)
    ]
    rows = {
        row["event_type"]: row for row in _rows(KALSHI_WS_TABLES, "ws_market_lifecycle", records)
    }
    assert set(rows) == set(frames)
    created = rows["created"]
    assert created["open_ts"] is not None and created["close_ts"] > created["open_ts"]
    assert created["exchange_index"] == 0 and created["result"] is None
    assert "additional_metadata" in json.loads(created["_extras"])["msg"]  # nested text kept whole
    determined = rows["determined"]
    assert determined["result"] in {"yes", "no"} and determined["settlement_value"] in {0.0, 1.0}
    assert determined["determination_ts"] is not None and determined["sending_ts_ms"] is not None
    assert all(row["market_ticker"].startswith("KX") for row in rows.values())


def test_a_new_field_inside_a_list_of_structs_is_not_hidden_by_its_column() -> None:
    """A key inside ``bids[]`` we do not type would be dropped, so the contract must not count ``bids`` as covering it."""
    book = _ALL_TABLES[("polymarket", "ws_book_snapshots")]
    covered = _covered(book)
    assert {"bids[].price", "bids[].size", "asks[].price", "asks[].size"} <= covered
    assert not _is_covered("bids[].order_count", covered)
    assert not _is_covered("bids", covered)


#: one frame of each other message of the lifecycle channel (event and milestone: recorded; fee: official example)
_OTHER_LIFECYCLE_FRAMES: dict[str, dict[str, Any]] = {
    "ws_event_lifecycle": {
        "type": "event_lifecycle",
        "sid": 1,
        "seq": 67,
        "msg": {
            "event_ticker": "KXA-26",
            "exchange_index": 0,
            "title": "T",
            "subtitle": "",
            "collateral_return_type": "",
            "series_ticker": "KXA",
        },
        "sending_ts_ms": 1795131951737,
    },
    "ws_milestones": {
        "type": "milestone_updated",
        "sid": 1,
        "seq": 68,
        "msg": {
            "milestone_id": "ea9c",
            "last_updated_ts_us": 1796349600445572,
            "milestone": {
                "category": "Crypto",
                "details": {},
                "id": "ea9c",
                "type": "one_off_milestone",
                "title": "BTC Hourly",
                "start_date": "2026-12-04T02:00:00Z",
                "end_date": "2026-12-04T03:00:00Z",
                "primary_event_tickers": ["KXA-26"],
                "related_event_tickers": ["KXA-26"],
                "source_ids": {},
            },
        },
        "sending_ts_ms": 1796349600454,
    },
    "ws_event_fees": {
        "type": "event_fee_update",
        "sid": 5,
        "seq": 69,
        "msg": {
            "event_ticker": "KXA-26",
            "fee_type_override": "quadratic",
            "fee_multiplier_override": 1,
        },
        "sending_ts_ms": 1669149841234,
    },
}


@pytest.mark.parametrize("table", sorted(_OTHER_LIFECYCLE_FRAMES))
def test_every_lifecycle_channel_message_is_counted_and_reaches_its_table(table: str) -> None:
    frame = _OTHER_LIFECYCLE_FRAMES[table]
    assert kalshi_sequence(json.dumps(frame).encode()) == frame["seq"]
    (row,) = _rows(KALSHI_WS_TABLES, table, [_record("lifecycle", frame)])
    assert (row["sid"], row["seq"]) == (frame["sid"], frame["seq"])
    assert row["sending_ts_ms"] == frame["sending_ts_ms"]


def test_an_unknown_message_with_a_seq_still_counts() -> None:
    """A type Kalshi adds later must not look like a gap (soak 3: each milestone_updated reconnected the socket)."""
    assert kalshi_sequence(b'{"type":"something_new","sid":1,"seq":3,"msg":{}}') == 3
    assert kalshi_sequence(b'{"type":"subscribed","id":1,"msg":{}}') is None
    for frame_type in ("milestone_updated", "event_fee_update"):
        with pytest.raises(ValueError, match="seq"):
            kalshi_sequence(json.dumps({"type": frame_type, "sid": 1, "msg": {}}).encode())
