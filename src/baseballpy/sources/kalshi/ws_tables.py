"""Declarative typed table definitions for Kalshi websocket journals.

Schemas come from the live Kalshi websocket probes (``docs/kalshi_ws_probe.json`` and
``tests/fixtures/market_ws/kalshi_examples.jsonl``). Keep this module free of ``websockets``,
network libraries, and database drivers.
"""

import pyarrow as pa

from baseballpy.core.marketnormalize import Column, MarketTable, make_gap_table

SOURCE = "kalshi"
KALSHI_WS_DOC = "sources/kalshi.md#websockets-probed-2026-11-18-task-market-recorder-22"

WS_TICKER = MarketTable(
    source=SOURCE,
    name="ws_ticker",
    channel="ticker",
    selector=lambda frame: frame.get("type") == "ticker",
    provider_ts=("msg", "ts_ms"),
    discriminants=(("type",),),
    columns=(
        Column("sid", pa.int64(), ("sid",)),
        Column("sending_ts_ms", pa.int64(), ("sending_ts_ms",)),
        Column("market_id", pa.string(), ("msg", "market_id")),
        Column("market_ticker", pa.string(), ("msg", "market_ticker")),
        Column("price_dollars", pa.float64(), ("msg", "price_dollars")),
        Column("yes_bid_dollars", pa.float64(), ("msg", "yes_bid_dollars")),
        Column("yes_ask_dollars", pa.float64(), ("msg", "yes_ask_dollars")),
        Column("volume_fp", pa.float64(), ("msg", "volume_fp")),
        Column("open_interest_fp", pa.float64(), ("msg", "open_interest_fp")),
        Column("dollar_volume", pa.float64(), ("msg", "dollar_volume")),
        Column("dollar_open_interest", pa.float64(), ("msg", "dollar_open_interest")),
        Column("yes_bid_size_fp", pa.float64(), ("msg", "yes_bid_size_fp")),
        Column("yes_ask_size_fp", pa.float64(), ("msg", "yes_ask_size_fp")),
        Column("last_trade_size_fp", pa.float64(), ("msg", "last_trade_size_fp")),
        Column("time", pa.string(), ("msg", "time")),
    ),
)

WS_TRADES = MarketTable(
    source=SOURCE,
    name="ws_trades",
    channel="trade",
    selector=lambda frame: frame.get("type") == "trade",
    provider_ts=("msg", "ts_ms"),
    discriminants=(("type",),),
    columns=(
        Column("sid", pa.int64(), ("sid",)),
        Column("seq", pa.int64(), ("seq",)),
        Column("sending_ts_ms", pa.int64(), ("sending_ts_ms",)),
        Column("trade_id", pa.string(), ("msg", "trade_id")),
        Column("market_ticker", pa.string(), ("msg", "market_ticker")),
        Column("yes_price_dollars", pa.float64(), ("msg", "yes_price_dollars")),
        Column("no_price_dollars", pa.float64(), ("msg", "no_price_dollars")),
        Column("count_fp", pa.float64(), ("msg", "count_fp")),
        Column("taker_side", pa.string(), ("msg", "taker_side")),
        Column("taker_outcome_side", pa.string(), ("msg", "taker_outcome_side")),
        Column("taker_book_side", pa.string(), ("msg", "taker_book_side")),
        Column("is_block_trade", pa.bool_(), ("msg", "is_block_trade")),
    ),
)

WS_BOOK_EVENTS = MarketTable(
    source=SOURCE,
    name="ws_book_events",
    channel="book",
    selector=lambda frame: frame.get("type") in {"orderbook_snapshot", "orderbook_delta"},
    provider_ts=("msg", "ts_ms"),
    columns=(
        Column(
            "event",
            pa.string(),
            ("type",),
            value_map=(("orderbook_snapshot", "snapshot"), ("orderbook_delta", "delta")),
        ),
        Column("sid", pa.int64(), ("sid",)),
        Column("seq", pa.int64(), ("seq",)),
        Column("sending_ts_ms", pa.int64(), ("sending_ts_ms",)),
        Column("market_ticker", pa.string(), ("msg", "market_ticker")),
        Column("market_id", pa.string(), ("msg", "market_id")),
        Column("clock", pa.int64(), ("msg", "clock")),
        Column("price_dollars", pa.float64(), ("msg", "price_dollars")),
        Column("delta_fp", pa.float64(), ("msg", "delta_fp")),
        Column("side", pa.string(), ("msg", "side")),
        Column("ts", pa.string(), ("msg", "ts")),
    ),
)

#: the ``market_lifecycle_v2`` channel carries every Kalshi market (a ticker filter is not supported, official spec,
#: ADR 150); times are Unix seconds as sent; the nested ``additional_metadata`` and ``price_ranges`` stay in ``_extras``
WS_MARKET_LIFECYCLE = MarketTable(
    source=SOURCE,
    name="ws_market_lifecycle",
    channel="lifecycle",
    selector=lambda frame: frame.get("type") == "market_lifecycle_v2",
    provider_ts=(),
    discriminants=(("type",),),
    columns=(
        Column("sid", pa.int64(), ("sid",)),
        Column("seq", pa.int64(), ("seq",)),
        Column("sending_ts_ms", pa.int64(), ("sending_ts_ms",)),
        Column("market_ticker", pa.string(), ("msg", "market_ticker")),
        Column("event_type", pa.string(), ("msg", "event_type")),
        Column("exchange_index", pa.int64(), ("msg", "exchange_index")),
        Column("open_ts", pa.int64(), ("msg", "open_ts")),
        Column("close_ts", pa.int64(), ("msg", "close_ts")),
        Column("determination_ts", pa.int64(), ("msg", "determination_ts")),
        Column("settled_ts", pa.int64(), ("msg", "settled_ts")),
        Column("result", pa.string(), ("msg", "result")),
        Column("settlement_value", pa.float64(), ("msg", "settlement_value")),
        Column("is_deactivated", pa.bool_(), ("msg", "is_deactivated")),
    ),
)

WS_GAPS = make_gap_table(SOURCE)

KALSHI_WS_TABLES: tuple[MarketTable, ...] = (
    WS_TICKER,
    WS_TRADES,
    WS_BOOK_EVENTS,
    WS_MARKET_LIFECYCLE,
    WS_GAPS,
)

KALSHI_WS_DESCRIPTIONS: dict[str, str] = {
    "ws_ticker": "Kalshi websocket ticker updates (price, best bid/ask, volume, open interest).",
    "ws_trades": "Kalshi websocket trade executions (price, size, taker side, block flag).",
    "ws_book_events": "Kalshi websocket order-book snapshot and delta events.",
    "ws_market_lifecycle": "Kalshi websocket market lifecycle events (created, activated, closed, determined, settled) for all markets.",
    "ws_gaps": "Kalshi websocket reconnect and sequence-gap markers recorded by the market recorder.",
}

__all__ = [
    "KALSHI_WS_DESCRIPTIONS",
    "KALSHI_WS_DOC",
    "KALSHI_WS_TABLES",
    "SOURCE",
    "WS_BOOK_EVENTS",
    "WS_GAPS",
    "WS_MARKET_LIFECYCLE",
    "WS_TICKER",
    "WS_TRADES",
]
