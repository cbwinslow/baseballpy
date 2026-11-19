"""Time join of a game (MLB live events) and a market (Kalshi trades) by arrival time (market-recorder 6.1).

Both sides are stamped by the same arrival clock (ADR 147). The test builds a small game and a small market
journal with known arrival times, converts the market journal into typed Parquet, and joins with a DuckDB
``ASOF JOIN``. It asserts the row count and the known pairs, and that the SQL in ``docs/QUICKSTART.md`` is
the SQL that is tested.
"""

import json
import re
from pathlib import Path

from baseballpy.core.clock import ClockConfig, check_clock
from baseballpy.core.config import LakeConfig
from baseballpy.core.marketjournal import MarketJournalWriter
from baseballpy.core.marketsegments import convert_journal
from baseballpy.database import BaseballDatabase
from baseballpy.sources import catalog
from baseballpy.sources.kalshi.ws_tables import KALSHI_WS_TABLES
from baseballpy.sources.mlb_api.live.broadcast import JsonlBroadcast
from baseballpy.sources.mlb_api.stream import LiveEvent

QUICKSTART = Path(__file__).resolve().parent.parent / "docs" / "QUICKSTART.md"
GAME_PK = 745123
TICKER = "KXMLBGAME-26JUN231310TESTAA-AAA"
T0 = 1_795_054_800_000_000  # microseconds since the epoch (UTC)

#: (arrival time in seconds after T0, yes price): the market side
TRADES = [(1.0, "0.5000"), (5.0, "0.5500"), (9.0, "0.4000"), (20.0, "0.4500")]
#: (event_index, arrival time in seconds after T0, kind): the game side
EVENTS = [(0, 0.5, "pitch"), (1, 6.0, "pitch"), (2, 9.0, "action"), (3, 30.0, "pitch")]
#: what the join must give: for each game event, the last trade at or before its arrival
EXPECTED = [(0, None), (1, 0.55), (2, 0.40), (3, 0.45)]


class _SettableClock:
    """A clock that returns the time the test sets (satisfies the journal's ``ClockLike``)."""

    def __init__(self) -> None:
        self.now = T0

    def now_us(self) -> int:
        return self.now


def _us(seconds: float) -> int:
    return T0 + round(seconds * 1_000_000)


def _quickstart_sql() -> str:
    """The SQL block of ``docs/QUICKSTART.md`` between the time-join markers."""
    text = QUICKSTART.read_text(encoding="utf-8")
    match = re.search(
        r"<!-- BEGIN time-join-sql -->\s*```sql\n(.*?)```\s*<!-- END time-join-sql -->",
        text,
        re.DOTALL,
    )
    assert match, "docs/QUICKSTART.md must hold the time-join SQL between its markers"
    return match.group(1)


def _write_game(path: Path) -> None:
    """The game side as ``baseballpy live --jsonl`` writes it: one line per event, with the arrival stamp."""
    events = [
        LiveEvent(
            game_pk=GAME_PK,
            at_bat_index=0,
            event_index=index,
            event_kind=kind,
            is_pitch=kind == "pitch",
            received_utc=_us(seconds),
            ts_utc=_us(seconds) - 400_000,  # the feed's own stamp is 0.4 s before we saw it
        )
        for index, seconds, kind in EVENTS
    ]
    broadcast = JsonlBroadcast(path)
    for event in events:
        broadcast.write(2026, event)
    broadcast.close()


def _write_market(lake: LakeConfig) -> Path:
    frame = json.loads(
        next(
            line
            for line in Path(__file__)
            .resolve()
            .parent.joinpath("fixtures", "market_ws", "kalshi_examples.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if '"type": "trade"' in line
        )
    )["frame"]
    clock = _SettableClock()
    writer = MarketJournalWriter(lake, "kalshi", clock=clock, max_messages=1)
    for seconds, price in TRADES:
        clock.now = _us(seconds)
        frame["msg"]["market_ticker"] = TICKER
        frame["msg"]["yes_price_dollars"] = price
        writer.append("trade", json.dumps(frame, separators=(",", ":")).encode("utf-8"))
    writer.close()
    report = convert_journal(lake, writer.path, KALSHI_WS_TABLES)
    assert report.rows == {"ws_trades": len(TRADES)}
    assert report.rejected == 0
    return writer.path


def test_asof_join_pairs_each_game_event_with_the_last_trade_before_it(tmp_path: Path) -> None:
    catalog.register_all()
    lake = LakeConfig(home=tmp_path)
    jsonl = tmp_path / "game.jsonl"
    _write_game(jsonl)
    _write_market(lake)

    with BaseballDatabase(db_path=":memory:", cache_config=lake).session() as con:
        rows = con.execute(
            _quickstart_sql(), {"game_pk": GAME_PK, "ticker": TICKER, "jsonl": str(jsonl)}
        ).fetchall()

    assert len(rows) == len(EVENTS)  # one row per game event, no duplicates, none lost
    by_event = {int(row[0]): row for row in rows}
    assert [(index, by_event[index][1]) for index, _ in EXPECTED] == EXPECTED
    # the age of the price (arrival of the event minus arrival of the trade) is exact
    assert by_event[1][2] == 1_000_000  # event at 6.0 s, trade at 5.0 s
    assert by_event[2][2] == 0  # same instant counts as "at or before"
    assert by_event[3][2] == 10_000_000
    assert by_event[0][2] is None  # nothing traded yet


def test_clock_check_is_logged_before_the_join_can_be_trusted(tmp_path: Path) -> None:
    """The join is only valid when both sides share a checked clock: the check returns a verdict to log."""
    result = check_clock(
        ClockConfig(servers=("test",)),
        query=lambda server, *, timeout_s, clock: (2.0, 5.0),
    )
    assert result.verdict == "ok"
    event = result.to_audit_event()
    assert event.operation == "clock_check"
    assert "verdict=ok" in event.destination
