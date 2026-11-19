"""Declarative typed table definitions for Polymarket websocket and REST snapshot journals.

Schemas come from the live Polymarket websocket probes (``docs/polymarket_ws_probe.json`` and
``tests/fixtures/market_ws/polymarket_*.jsonl``). Keep this module free of ``websockets``,
network libraries, and database drivers.
"""

import pyarrow as pa

from baseballpy.core.marketnormalize import Column, MarketTable, make_gap_table

SOURCE = "polymarket"
POLYMARKET_WS_DOC = "sources/polymarket.md#websockets-probed-2026-11-18-task-market-recorder-21"

BOOK_LEVEL_TYPE: pa.DataType = pa.list_(
    pa.struct([pa.field("price", pa.float64()), pa.field("size", pa.float64())])
)

WS_PRICE_CHANGES = MarketTable(
    source=SOURCE,
    name="ws_price_changes",
    channel="market",
    selector=lambda frame: frame.get("event_type") == "price_change",
    fan_out=("price_changes",),
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column("market", pa.string(), ("market",)),
        Column("asset_id", pa.string(), ("asset_id",)),
        Column("price", pa.float64(), ("price",)),
        Column("size", pa.float64(), ("size",)),
        Column("side", pa.string(), ("side",)),
        Column("hash", pa.string(), ("hash",)),
        Column("best_bid", pa.float64(), ("best_bid",)),
        Column("best_ask", pa.float64(), ("best_ask",)),
    ),
)

WS_LAST_TRADES = MarketTable(
    source=SOURCE,
    name="ws_last_trades",
    channel="market",
    selector=lambda frame: frame.get("event_type") == "last_trade_price",
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column("market", pa.string(), ("market",)),
        Column("asset_id", pa.string(), ("asset_id",)),
        Column("price", pa.float64(), ("price",)),
        Column("size", pa.float64(), ("size",)),
        Column("fee_rate_bps", pa.float64(), ("fee_rate_bps",)),
        Column("side", pa.string(), ("side",)),
        Column("transaction_hash", pa.string(), ("transaction_hash",)),
    ),
)

WS_BOOK_SNAPSHOTS = MarketTable(
    source=SOURCE,
    name="ws_book_snapshots",
    channel="market",
    extra_channels=("snapshot",),
    selector=lambda frame: frame.get("event_type") == "book",
    channel_selectors=(("snapshot", lambda _frame: True),),
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column(
            "origin",
            pa.string(),
            (),
            channel_values=(("market", "ws"), ("snapshot", "rest")),
        ),
        Column("market", pa.string(), ("market",)),
        Column("asset_id", pa.string(), ("asset_id",)),
        Column("hash", pa.string(), ("hash",)),
        Column("tick_size", pa.float64(), ("tick_size",)),
        Column("last_trade_price", pa.float64(), ("last_trade_price",)),
        Column("min_order_size", pa.float64(), ("min_order_size",)),
        Column("neg_risk", pa.bool_(), ("neg_risk",)),
        Column("bids", BOOK_LEVEL_TYPE, ("bids",)),
        Column("asks", BOOK_LEVEL_TYPE, ("asks",)),
    ),
)

WS_SPORTS = MarketTable(
    source=SOURCE,
    name="ws_sports",
    channel="sports",
    selector=lambda _frame: True,
    provider_ts=(),
    columns=(
        Column("gameId", pa.int64(), ("gameId",)),
        Column("sportradarGameId", pa.string(), ("sportradarGameId",)),
        Column("leagueAbbreviation", pa.string(), ("leagueAbbreviation",)),
        Column("homeTeam", pa.string(), ("homeTeam",)),
        Column("awayTeam", pa.string(), ("awayTeam",)),
        Column("status", pa.string(), ("status",)),
        Column("score", pa.string(), ("score",)),
        Column("elapsed", pa.string(), ("elapsed",)),
        Column("period", pa.string(), ("period",)),
        Column("live", pa.bool_(), ("live",)),
        Column("ended", pa.bool_(), ("ended",)),
    ),
)

WS_GAPS = make_gap_table(SOURCE)

POLYMARKET_WS_TABLES: tuple[MarketTable, ...] = (
    WS_PRICE_CHANGES,
    WS_LAST_TRADES,
    WS_BOOK_SNAPSHOTS,
    WS_SPORTS,
    WS_GAPS,
)

POLYMARKET_WS_DESCRIPTIONS: dict[str, str] = {
    "ws_price_changes": "Polymarket CLOB websocket price-level change events (one row per level update).",
    "ws_last_trades": "Polymarket CLOB websocket last-trade-price events.",
    "ws_book_snapshots": "Polymarket CLOB full order-book snapshots from websocket frames and REST reconnect resyncs.",
    "ws_sports": "Polymarket live sports-scores websocket updates.",
    "ws_gaps": "Polymarket websocket reconnect gap markers recorded by the market recorder.",
}

__all__ = [
    "BOOK_LEVEL_TYPE",
    "POLYMARKET_WS_DESCRIPTIONS",
    "POLYMARKET_WS_DOC",
    "POLYMARKET_WS_TABLES",
    "SOURCE",
    "WS_BOOK_SNAPSHOTS",
    "WS_GAPS",
    "WS_LAST_TRADES",
    "WS_PRICE_CHANGES",
    "WS_SPORTS",
]
