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

#: the next four tables need ``custom_feature_enabled`` in the subscribe frame, except ``tick_size_change``
#: (official AsyncAPI spec, ADR 150); ``new_market`` and ``market_resolved`` are not limited to our tokens
WS_BEST_BID_ASK = MarketTable(
    source=SOURCE,
    name="ws_best_bid_ask",
    channel="market",
    selector=lambda frame: frame.get("event_type") == "best_bid_ask",
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column("market", pa.string(), ("market",)),
        Column("asset_id", pa.string(), ("asset_id",)),
        Column("best_bid", pa.float64(), ("best_bid",)),
        Column("best_ask", pa.float64(), ("best_ask",)),
        Column("spread", pa.float64(), ("spread",)),
    ),
)

WS_TICK_SIZE_CHANGES = MarketTable(
    source=SOURCE,
    name="ws_tick_size_changes",
    channel="market",
    selector=lambda frame: frame.get("event_type") == "tick_size_change",
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column("market", pa.string(), ("market",)),
        Column("asset_id", pa.string(), ("asset_id",)),
        Column("old_tick_size", pa.float64(), ("old_tick_size",)),
        Column("new_tick_size", pa.float64(), ("new_tick_size",)),
    ),
)

WS_NEW_MARKETS = MarketTable(
    source=SOURCE,
    name="ws_new_markets",
    channel="market",
    selector=lambda frame: frame.get("event_type") == "new_market",
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column("id", pa.string(), ("id",)),
        Column("market", pa.string(), ("market",)),
        Column("condition_id", pa.string(), ("condition_id",)),
        Column("question", pa.string(), ("question",)),
        Column("slug", pa.string(), ("slug",)),
        Column("description", pa.string(), ("description",)),
        Column("active", pa.bool_(), ("active",)),
        Column("asset_ids", pa.list_(pa.string()), ("assets_ids",)),
        Column("clob_token_ids", pa.list_(pa.string()), ("clob_token_ids",)),
        Column("outcomes", pa.list_(pa.string()), ("outcomes",)),
        Column("tags", pa.list_(pa.string()), ("tags",)),
        Column("sports_market_type", pa.string(), ("sports_market_type",)),
        Column("line", pa.float64(), ("line",)),
        Column("game_start_time", pa.string(), ("game_start_time",)),
        Column("group_item_title", pa.string(), ("group_item_title",)),
        Column("order_price_min_tick_size", pa.float64(), ("order_price_min_tick_size",)),
        Column("taker_base_fee", pa.float64(), ("taker_base_fee",)),
        Column("fees_enabled", pa.bool_(), ("fees_enabled",)),
        Column("event_id", pa.string(), ("event_message", "id")),
        Column("event_ticker", pa.string(), ("event_message", "ticker")),
        Column("event_slug", pa.string(), ("event_message", "slug")),
        Column("event_title", pa.string(), ("event_message", "title")),
        Column("event_description", pa.string(), ("event_message", "description")),
    ),
)

WS_MARKET_RESOLVED = MarketTable(
    source=SOURCE,
    name="ws_market_resolved",
    channel="market",
    selector=lambda frame: frame.get("event_type") == "market_resolved",
    provider_ts=("timestamp",),
    discriminants=(("event_type",),),
    columns=(
        Column("id", pa.string(), ("id",)),
        Column("market", pa.string(), ("market",)),
        Column("asset_ids", pa.list_(pa.string()), ("assets_ids",)),
        Column("winning_asset_id", pa.string(), ("winning_asset_id",)),
        Column("winning_outcome", pa.string(), ("winning_outcome",)),
        Column("tags", pa.list_(pa.string()), ("tags",)),
        Column("event_id", pa.string(), ("event_message", "id")),
        Column("event_ticker", pa.string(), ("event_message", "ticker")),
        Column("event_slug", pa.string(), ("event_message", "slug")),
        Column("event_title", pa.string(), ("event_message", "title")),
        Column("event_description", pa.string(), ("event_message", "description")),
    ),
)

WS_GAPS = make_gap_table(SOURCE)

POLYMARKET_WS_TABLES: tuple[MarketTable, ...] = (
    WS_PRICE_CHANGES,
    WS_LAST_TRADES,
    WS_BOOK_SNAPSHOTS,
    WS_BEST_BID_ASK,
    WS_TICK_SIZE_CHANGES,
    WS_NEW_MARKETS,
    WS_MARKET_RESOLVED,
    WS_SPORTS,
    WS_GAPS,
)

POLYMARKET_WS_DESCRIPTIONS: dict[str, str] = {
    "ws_price_changes": "Polymarket CLOB websocket price-level change events (one row per level update).",
    "ws_last_trades": "Polymarket CLOB websocket last-trade-price events.",
    "ws_book_snapshots": "Polymarket CLOB full order-book snapshots from websocket frames and REST reconnect resyncs.",
    "ws_best_bid_ask": "Polymarket CLOB websocket best bid and ask updates (needs the custom-feature subscribe flag).",
    "ws_tick_size_changes": "Polymarket CLOB websocket tick-size changes of a token.",
    "ws_new_markets": "Polymarket websocket new-market announcements (all markets, not only the subscribed tokens).",
    "ws_market_resolved": "Polymarket websocket market-resolution events with the winning token and outcome.",
    "ws_sports": "Polymarket live sports-scores websocket updates.",
    "ws_gaps": "Polymarket websocket reconnect gap markers recorded by the market recorder.",
}

__all__ = [
    "BOOK_LEVEL_TYPE",
    "POLYMARKET_WS_DESCRIPTIONS",
    "POLYMARKET_WS_DOC",
    "POLYMARKET_WS_TABLES",
    "SOURCE",
    "WS_BEST_BID_ASK",
    "WS_BOOK_SNAPSHOTS",
    "WS_GAPS",
    "WS_LAST_TRADES",
    "WS_MARKET_RESOLVED",
    "WS_NEW_MARKETS",
    "WS_PRICE_CHANGES",
    "WS_SPORTS",
    "WS_TICK_SIZE_CHANGES",
]
