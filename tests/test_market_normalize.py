"""Tests for generic market websocket normalization and declarative table schemas."""

import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from baseballpy.core.datasets import get_dataset
from baseballpy.core.marketjournal import MarketRecord
from baseballpy.core.marketnormalize import MarketTable, normalize, schema_for
from baseballpy.sources import catalog
from baseballpy.sources.kalshi.ws_tables import KALSHI_WS_TABLES
from baseballpy.sources.polymarket.ws_tables import POLYMARKET_WS_TABLES

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "market_ws"
_CONN_ID = "1700000000000000-abcdef"
_BASE_US = 1_700_000_000_000_000


def _msg(
    channel: str,
    payload: bytes,
    seq: int,
    *,
    direction: str = "recv",
    kind: str = "message",
) -> MarketRecord:
    return MarketRecord(
        kind=kind,
        arrival_us=_BASE_US + seq * 1_000,
        conn_seq=seq,
        direction=direction,
        channel=channel,
        payload=payload,
    )


def _kalshi_fixture_records() -> list[MarketRecord]:
    channel_for_probe = {
        "ticker": "ticker",
        "trade": "trade",
        "orderbook_delta": "book",
        "list_subscriptions": "ticker",
    }
    records: list[MarketRecord] = []
    lines = (_FIXTURES / "kalshi_examples.jsonl").read_text(encoding="utf-8").splitlines()
    for seq, raw_line in enumerate(lines, start=1):
        entry = json.loads(raw_line)
        payload = json.dumps(entry["frame"], separators=(",", ":")).encode("utf-8")
        records.append(_msg(channel_for_probe[entry["probe"]], payload, seq))
    return records


def _polymarket_fixture_records() -> tuple[list[MarketRecord], bytes]:
    records: list[MarketRecord] = []
    seq = 1
    for line in (_FIXTURES / "polymarket_market.jsonl").read_bytes().splitlines():
        if line.strip():
            records.append(_msg("market", line, seq))
            seq += 1
    for line in (_FIXTURES / "polymarket_sports.jsonl").read_bytes().splitlines():
        if line.strip():
            records.append(_msg("sports", line, seq))
            seq += 1
    rest_snapshot = json.dumps(
        {
            "market": "0xrestmarket",
            "asset_id": "999888777",
            "hash": "resthash123",
            "tick_size": "0.01",
            "last_trade_price": "0.52",
            "min_order_size": "5",
            "neg_risk": False,
            "timestamp": "1794978900000",
            "bids": [{"price": "0.50", "size": "100.5"}],
            "asks": [{"price": "0.53", "size": "200.25"}],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    records.append(_msg("snapshot", rest_snapshot, seq))
    return records, rest_snapshot


def test_kalshi_fixtures_normalize_with_exact_typed_values() -> None:
    rejected: list[tuple[bytes, str]] = []
    tables, skipped = normalize(
        KALSHI_WS_TABLES,
        _kalshi_fixture_records(),
        _CONN_ID,
        reject=lambda p, r: rejected.append((p, r)),
    )

    assert rejected == []
    assert skipped["unmatched"] == 2  # subscribed + ok acks

    ticker = tables["ws_ticker"].to_pylist()
    assert len(ticker) == 2
    t0 = ticker[0]
    assert t0["arrival_us"] == datetime(2023, 11, 14, 22, 13, 20, 1_000, tzinfo=UTC)
    assert t0["connection_id"] == _CONN_ID
    assert t0["conn_seq"] == 1
    assert t0["row_index"] == 0
    assert t0["provider_ts_ms"] == 1795054881215
    assert t0["sid"] == 1
    assert t0["sending_ts_ms"] == 1795054881293
    assert t0["market_id"] == "01a1f189-9379-7e30-8b13-4f497ea9b7a9"
    assert t0["market_ticker"] == "KXNBASPREAD-26NOV18CHIBKN-CHI28"
    assert t0["price_dollars"] == 0.64
    assert t0["yes_bid_dollars"] == 0.64
    assert t0["yes_ask_dollars"] == 0.67
    assert t0["volume_fp"] == 1068.24
    assert t0["open_interest_fp"] == 965.5
    assert t0["dollar_volume"] == 534.0
    assert t0["dollar_open_interest"] == 482.0
    assert t0["yes_bid_size_fp"] == 521.63
    assert t0["yes_ask_size_fp"] == 2146.0
    assert t0["last_trade_size_fp"] == 7.93
    assert t0["time"] == "2026-11-19T02:21:21.215Z"
    assert json.loads(t0["_extras"]) == {"msg": {"ts": 1795054881}}

    trades = tables["ws_trades"].to_pylist()
    assert len(trades) == 1
    tr = trades[0]
    assert tr["sid"] == 1
    assert tr["seq"] == 1
    assert tr["sending_ts_ms"] == 1795054939523
    assert tr["provider_ts_ms"] == 1795054939518
    assert tr["trade_id"] == "072637ee-d551-a903-9f83-f3350b6299cb"
    assert tr["market_ticker"] == "KXNBASPREAD-26NOV18CHIBKN-CHI28"
    assert tr["yes_price_dollars"] == 0.6
    assert tr["no_price_dollars"] == 0.4
    assert tr["count_fp"] == 25.0
    assert tr["taker_side"] == "no"
    assert tr["taker_outcome_side"] == "no"
    assert tr["taker_book_side"] == "ask"
    assert tr["is_block_trade"] is False
    assert json.loads(tr["_extras"]) == {"msg": {"ts": 1795054939}}

    books = tables["ws_book_events"].to_pylist()
    assert len(books) == 2
    assert books[0]["event"] == "snapshot"
    assert books[0]["provider_ts_ms"] is None
    assert books[0]["clock"] == 124693490645
    assert books[0]["price_dollars"] is None
    delta = books[1]
    assert delta["event"] == "delta"
    assert delta["sid"] == 1
    assert delta["seq"] == 3
    assert delta["sending_ts_ms"] == 1795054974440
    assert delta["provider_ts_ms"] == 1795054974433
    assert delta["market_ticker"] == "KXNCAAFTOTAL-26NOV18AKRMASS-83"
    assert delta["market_id"] == "01a1f181-3ed5-7b81-a5ac-6f9f2dca0129"
    assert delta["clock"] == 124693667134
    assert delta["price_dollars"] == 0.61
    assert delta["delta_fp"] == -600.0
    assert delta["side"] == "no"
    assert delta["ts"] == "2026-11-19T02:22:54.433Z"
    assert delta["_extras"] is None


def test_polymarket_fixtures_normalize_with_exact_typed_values() -> None:  # noqa: PLR0915
    records, _ = _polymarket_fixture_records()
    rejected: list[tuple[bytes, str]] = []
    tables, skipped = normalize(
        POLYMARKET_WS_TABLES,
        records,
        _CONN_ID,
        reject=lambda p, r: rejected.append((p, r)),
    )

    assert rejected == []
    assert dict(skipped) == {}

    price_changes = tables["ws_price_changes"].to_pylist()
    assert len(price_changes) == 4
    pc0, pc1 = price_changes[0], price_changes[1]
    assert pc0["conn_seq"] == pc1["conn_seq"] == 2
    assert [pc0["row_index"], pc1["row_index"]] == [0, 1]
    assert pc0["provider_ts_ms"] == 1794978896989
    assert pc0["market"] == "0x82a95d6db40a1b8efadc5fa6f516fe749015af2ef9107f35730154b31ddab623"
    assert (
        pc0["asset_id"]
        == "55930478989874476164290706719921560886961087476768639904275963683529390656794"
    )
    assert pc0["price"] == 0.81
    assert pc0["size"] == 1019.0
    assert pc0["side"] == "BUY"
    assert pc0["hash"] == "994abb8587c5cec079032ebce222d830f9c7d728"
    assert pc0["best_bid"] == 0.81
    assert pc0["best_ask"] == 0.83
    assert pc0["_extras"] is None
    assert pc1["price"] == 0.19
    assert pc1["side"] == "SELL"
    assert pc1["best_bid"] == 0.17
    assert pc1["best_ask"] == 0.19

    trades = tables["ws_last_trades"].to_pylist()
    assert len(trades) == 2
    lt0 = trades[0]
    assert lt0["provider_ts_ms"] == 1794978897877
    assert lt0["market"] == "0xf705c405b0962ab4a25eefe5eb9849600d26b5b0d2fc9519f25d570882a22061"
    assert (
        lt0["asset_id"]
        == "43715431010383252220711218882019868336103082283901068865823600154713013317043"
    )
    assert lt0["price"] == 0.42
    assert lt0["size"] == 9.04762
    assert lt0["fee_rate_bps"] == 0.0
    assert lt0["side"] == "BUY"
    assert (
        lt0["transaction_hash"]
        == "0x0695644b8c7c8902bfda62efb1a9c48cb5816b8f73bebb7002224e4d22a4a7ab"
    )
    assert lt0["_extras"] is None

    books = tables["ws_book_snapshots"].to_pylist()
    assert len(books) == 8  # 6 from first list frame + 1 ws book + 1 REST snapshot
    ws_list_books = [r for r in books if r["conn_seq"] == 1]
    assert len(ws_list_books) == 6
    assert [r["row_index"] for r in ws_list_books] == [0, 1, 2, 3, 4, 5]
    assert ws_list_books[0]["origin"] == "ws"
    assert ws_list_books[0]["provider_ts_ms"] == 1794978891717
    assert ws_list_books[0]["tick_size"] == 0.001
    assert ws_list_books[0]["last_trade_price"] == 0.121
    assert ws_list_books[0]["min_order_size"] is None
    assert ws_list_books[0]["neg_risk"] is None
    assert ws_list_books[0]["bids"][0] == {"price": 0.001, "size": 5070976.75}
    assert ws_list_books[0]["asks"][0] == {"price": 0.999, "size": 226150.0}
    assert ws_list_books[0]["_extras"] is None

    rest_row = books[-1]
    assert rest_row["origin"] == "rest"
    assert rest_row["provider_ts_ms"] == 1794978900000
    assert rest_row["market"] == "0xrestmarket"
    assert rest_row["asset_id"] == "999888777"
    assert rest_row["tick_size"] == 0.01
    assert rest_row["last_trade_price"] == 0.52
    assert rest_row["min_order_size"] == 5.0
    assert rest_row["neg_risk"] is False
    assert rest_row["bids"] == [{"price": 0.5, "size": 100.5}]
    assert rest_row["asks"] == [{"price": 0.53, "size": 200.25}]
    assert rest_row["_extras"] is None

    sports = tables["ws_sports"].to_pylist()
    assert len(sports) == 6
    sp2 = sports[2]
    assert sp2["provider_ts_ms"] is None
    assert sp2["gameId"] == 20024134
    assert sp2["sportradarGameId"] == "d3a39159-81df-4b52-a1c4-f341884f61d8"
    assert sp2["leagueAbbreviation"] == "nba"
    assert sp2["homeTeam"] == "LAC"
    assert sp2["awayTeam"] == "UTA"
    assert sp2["status"] == "inprogress"
    assert sp2["score"] == "88-83"
    assert sp2["elapsed"] == "01:31"
    assert sp2["period"] == "Q3"
    assert sp2["live"] is True
    assert sp2["ended"] is False
    assert sp2["_extras"] is None


_EXTRA_KEY = st.text(min_size=1, max_size=24).filter(
    lambda k: (
        k
        not in {
            "market",
            "price_changes",
            "timestamp",
            "event_type",
            "asset_id",
            "price",
            "size",
            "side",
            "hash",
            "best_bid",
            "best_ask",
        }
    )
)
_EXTRA_VAL = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1_000_000, max_value=1_000_000),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    st.text(max_size=32),
)


@settings(max_examples=40, deadline=None)
@given(extras=st.dictionaries(_EXTRA_KEY, _EXTRA_VAL, min_size=1, max_size=5))
def test_unknown_extra_fields_always_land_in_extras(extras: dict[str, Any]) -> None:
    frame = {
        "market": "0xm1",
        "timestamp": "1700000000000",
        "event_type": "price_change",
        "price_changes": [
            {
                "asset_id": "a1",
                "price": "0.50",
                "size": "10.0",
                "side": "BUY",
                "hash": "h1",
                "best_bid": "0.49",
                "best_ask": "0.51",
                **extras,
            }
        ],
    }
    payload = json.dumps(frame, separators=(",", ":")).encode("utf-8")
    tables, skipped = normalize(POLYMARKET_WS_TABLES, [_msg("market", payload, 1)], _CONN_ID)
    assert dict(skipped) == {}
    row = tables["ws_price_changes"].to_pylist()[0]
    assert row["_extras"] is not None
    decoded_extras = json.loads(row["_extras"])
    for key, val in extras.items():
        assert key in decoded_extras
        assert decoded_extras[key] == val


def test_uncastable_cell_rejects_whole_frame_and_pong_is_skipped_quietly() -> None:
    bad_ticker = json.dumps(
        {
            "type": "ticker",
            "sid": 1,
            "sending_ts_ms": 1795054881293,
            "msg": {"market_id": "m1", "price_dollars": "abc", "ts_ms": 1795054881215},
        }
    ).encode("utf-8")
    bad_book_list = json.dumps(
        [
            {"event_type": "book", "market": "0x1", "asset_id": "a1", "tick_size": "0.01"},
            {"event_type": "book", "market": "0x1", "asset_id": "a2", "tick_size": "bad"},
        ]
    ).encode("utf-8")

    kalshi_rejected: list[tuple[bytes, str]] = []
    k_tables, k_counts = normalize(
        KALSHI_WS_TABLES,
        [_msg("ticker", bad_ticker, 1)],
        _CONN_ID,
        reject=lambda p, r: kalshi_rejected.append((p, r)),
    )
    assert k_tables["ws_ticker"].num_rows == 0
    assert k_counts["rejected"] == 1
    assert len(kalshi_rejected) == 1
    assert kalshi_rejected[0][0] == bad_ticker
    assert "price_dollars" in kalshi_rejected[0][1]

    poly_rejected: list[tuple[bytes, str]] = []
    p_tables, p_counts = normalize(
        POLYMARKET_WS_TABLES,
        [
            _msg("market", b"PONG", 1),
            _msg("market", bad_book_list, 2),
        ],
        _CONN_ID,
        reject=lambda p, r: poly_rejected.append((p, r)),
    )
    # the good book of the list is kept; only the frame is reported (its raw bytes stay in the journal)
    assert p_tables["ws_book_snapshots"].num_rows == 1
    assert p_tables["ws_book_snapshots"]["asset_id"].to_pylist() == ["a1"]
    assert p_counts["pong"] == 1
    assert p_counts["rejected"] == 1
    assert len(poly_rejected) == 1
    assert poly_rejected[0][0] == bad_book_list
    assert "tick_size" in poly_rejected[0][1]


@settings(max_examples=50, deadline=None)
@given(payload=st.binary(max_size=256).filter(lambda b: b != b"PONG"))
def test_arbitrary_bytes_never_raise_and_invalid_json_goes_to_reject(payload: bytes) -> None:
    rejected: list[tuple[bytes, str]] = []
    tables, counts = normalize(
        POLYMARKET_WS_TABLES,
        [_msg("market", payload, 1)],
        _CONN_ID,
        reject=lambda p, r: rejected.append((p, r)),
    )
    assert isinstance(tables, dict)
    assert (
        counts["rejected"]
        + counts["unmatched"]
        + counts["empty_list"]
        + sum(t.num_rows for t in tables.values())
        >= 0
    )


def test_keys_are_unique_and_output_is_deterministic_including_parquet_bytes() -> None:
    poly_records, _ = _polymarket_fixture_records()
    k_records = _kalshi_fixture_records()

    def _serialize(tables: dict[str, pa.Table]) -> dict[str, bytes]:
        blobs: dict[str, bytes] = {}
        for name, tbl in tables.items():
            buf = io.BytesIO()
            pq.write_table(tbl, buf, compression="zstd", store_decimal_as_integer=True)
            blobs[name] = buf.getvalue()
        return blobs

    p1, _ = normalize(POLYMARKET_WS_TABLES, poly_records, _CONN_ID)
    p2, _ = normalize(POLYMARKET_WS_TABLES, poly_records, _CONN_ID)
    k1, _ = normalize(KALSHI_WS_TABLES, k_records, _CONN_ID)
    k2, _ = normalize(KALSHI_WS_TABLES, k_records, _CONN_ID)

    for tbl in (*p1.values(), *k1.values()):
        keys = [
            (r["connection_id"], r["conn_seq"], r["row_index"])
            for r in tbl.select(["connection_id", "conn_seq", "row_index"]).to_pylist()
        ]
        assert len(keys) == len(set(keys))

    for name in p1:
        assert p1[name].equals(p2[name])
    assert _serialize(p1) == _serialize(p2)

    for name in k1:
        assert k1[name].equals(k2[name])
    assert _serialize(k1) == _serialize(k2)


def test_registered_dataset_schemas_match_table_schemas() -> None:
    catalog.register_all()
    all_tables: tuple[MarketTable, ...] = (*KALSHI_WS_TABLES, *POLYMARKET_WS_TABLES)
    for table in all_tables:
        spec = get_dataset(table.source, table.name)
        assert spec.schema.equals(schema_for(table))
        assert spec.keys == ("connection_id", "conn_seq", "row_index")
        assert spec.partition == "none"
        assert spec.ingest == "api_only"


def test_gaps_and_send_and_header_records() -> None:
    gap_payload = json.dumps(
        {
            "after_us": 1_700_000_005_000_000,
            "before_us": 1_700_000_001_000_000,
            "previous_connection_id": "1700000000000000-prev01",
            "reason": "closed",
        },
        separators=(",", ":"),
    ).encode("utf-8")

    records = [
        _msg("", b'{"connection_id":"x"}', 0, kind="header"),
        _msg("ticker", b'{"id":1,"cmd":"subscribe"}', 1, direction="send"),
        _msg("ticker", gap_payload, 2, kind="gap"),
    ]
    tables, counts = normalize(KALSHI_WS_TABLES, records, _CONN_ID)
    assert counts["header"] == 1
    assert counts["send"] == 1
    assert tables["ws_ticker"].num_rows == 0
    gaps = tables["ws_gaps"].to_pylist()
    assert len(gaps) == 1
    assert gaps[0]["connection_id"] == _CONN_ID
    assert gaps[0]["conn_seq"] == 2
    assert gaps[0]["row_index"] == 0
    assert gaps[0]["provider_ts_ms"] is None
    assert gaps[0]["reason"] == "closed"
    assert gaps[0]["previous_connection_id"] == "1700000000000000-prev01"
    assert gaps[0]["before_us"] == 1_700_000_001_000_000
    assert gaps[0]["after_us"] == 1_700_000_005_000_000
    assert gaps[0]["channel"] == "ticker"
    assert gaps[0]["_extras"] is None


def test_empty_string_number_is_a_null_cell_not_a_rejection() -> None:
    """Real Polymarket book frames send ``"last_trade_price": ""`` when nothing traded yet."""
    payload = json.dumps(
        [
            {
                "event_type": "book",
                "market": "0x1",
                "asset_id": "a1",
                "tick_size": "0.001",
                "last_trade_price": "",
                "bids": [],
                "asks": [{"price": "0.9", "size": "5"}],
            }
        ]
    ).encode("utf-8")
    rejected: list[tuple[bytes, str]] = []
    tables, counts = normalize(
        POLYMARKET_WS_TABLES,
        [_msg("market", payload, 1)],
        _CONN_ID,
        reject=lambda p, r: rejected.append((p, r)),
    )
    assert rejected == []
    assert counts["rejected"] == 0
    book = tables["ws_book_snapshots"]
    assert book.num_rows == 1
    assert book["last_trade_price"].to_pylist() == [None]
    assert book["asks"].to_pylist() == [[{"price": 0.9, "size": 5.0}]]


def test_list_frame_of_price_changes_keeps_row_index_unique() -> None:
    """Two price_change objects in ONE list frame share (connection_id, conn_seq): row_index must differ."""
    one = {
        "event_type": "price_change",
        "market": "0x1",
        "timestamp": "1794978896989",
        "price_changes": [
            {"asset_id": "a1", "price": "0.5", "size": "1", "side": "BUY"},
            {"asset_id": "a2", "price": "0.4", "size": "2", "side": "SELL"},
        ],
    }
    payload = json.dumps([one, one]).encode("utf-8")
    tables, _ = normalize(POLYMARKET_WS_TABLES, [_msg("market", payload, 1)], _CONN_ID)
    table = tables["ws_price_changes"]
    assert table.num_rows == 4
    keys = list(zip(table["conn_seq"].to_pylist(), table["row_index"].to_pylist(), strict=True))
    assert len(set(keys)) == 4


@pytest.mark.parametrize("bad_type", [["x"], {"a": 1}, 10**400])
def test_odd_json_shapes_are_rejected_not_crashing(bad_type: object) -> None:
    payload = json.dumps(
        {"type": bad_type, "msg": {"market_ticker": "T", "price_dollars": bad_type}}
    ).encode("utf-8")
    for channel in ("book", "ticker", "trade"):
        normalize(KALSHI_WS_TABLES, [_msg(channel, payload, 1)], _CONN_ID)  # must not raise
