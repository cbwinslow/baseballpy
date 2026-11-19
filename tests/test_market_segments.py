"""Tests for converting market websocket journals into atomic Parquet segments."""

import json
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest

from baseballpy.core.config import MARKET_WS_DIRNAME, LakeConfig, QuarantineConfig
from baseballpy.core.marketjournal import MarketJournalWriter
from baseballpy.core.marketsegments import convert_all, convert_journal
from baseballpy.core.quarantine import Quarantine
from baseballpy.database import BaseballDatabase
from baseballpy.sources.kalshi.ws_tables import KALSHI_WS_TABLES
from baseballpy.sources.polymarket.ws_tables import POLYMARKET_WS_TABLES

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "market_ws"


class _FakeClock:
    """Deterministic microsecond clock for tests (satisfies ``ClockLike``)."""

    def __init__(self, start_us: int = 1_795_054_880_000_000, step_us: int = 1_000) -> None:
        self._now_us = start_us
        self._step_us = step_us

    def now_us(self) -> int:
        current = self._now_us
        self._now_us += self._step_us
        return current


def _kalshi_frames() -> dict[str, bytes]:
    by_type: dict[str, bytes] = {}
    for line in (_FIXTURES / "kalshi_examples.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        by_type.setdefault(
            item["type"], json.dumps(item["frame"], separators=(",", ":")).encode("utf-8")
        )
    return by_type


def test_convert_journal_writes_readable_parquet_and_is_idempotent(tmp_path: Path) -> None:
    lake = LakeConfig(home=tmp_path)
    frames = _kalshi_frames()
    clock = _FakeClock()

    writer = MarketJournalWriter(lake, "kalshi", clock=clock, max_messages=1)
    writer.append("ticker", b'{"id":1,"cmd":"subscribe"}', direction="send")
    writer.append("ticker", frames["ticker"])
    writer.append("trade", frames["trade"])
    writer.append("book", frames["orderbook_delta"])
    writer.append(
        "ticker",
        json.dumps(
            {
                "after_us": 1_795_054_880_010_000,
                "before_us": 1_795_054_880_005_000,
                "previous_connection_id": "1795054000000000-000001",
                "reason": "closed",
            },
            separators=(",", ":"),
        ).encode("utf-8"),
        kind="gap",
    )
    writer.close()

    r1 = convert_journal(lake, writer.path, KALSHI_WS_TABLES)
    assert r1.rows == {"ws_ticker": 1, "ws_trades": 1, "ws_book_events": 1, "ws_gaps": 1}
    assert r1.skipped == {"header": 1, "send": 1}
    assert r1.rejected == 0
    assert r1.torn_bytes == 0
    assert r1.good_bytes == writer.path.stat().st_size

    ticker_file = lake.processed_dir("kalshi", "ws_ticker") / f"part-{writer.connection_id}.parquet"
    assert ticker_file.is_file()
    assert pq.read_table(ticker_file).num_rows == 1

    r2 = convert_journal(lake, writer.path, KALSHI_WS_TABLES)
    assert r2.rows == r1.rows
    assert pq.read_table(ticker_file).num_rows == 1
    assert list(tmp_path.rglob("*.part")) == []
    glob_pattern = (lake.processed_dir("kalshi", "ws_ticker") / "*.parquet").as_posix()
    duck_rows = duckdb.sql(
        f"SELECT market_ticker, price_dollars FROM read_parquet('{glob_pattern}')"  # noqa: S608
    ).fetchall()
    assert duck_rows == [("KXNBASPREAD-26NOV18CHIBKN-CHI28", 0.64)]


def test_convert_while_journal_is_open_adds_new_rows_without_duplicates(tmp_path: Path) -> None:
    lake = LakeConfig(home=tmp_path)
    frames = _kalshi_frames()
    writer = MarketJournalWriter(
        lake, "kalshi", clock=_FakeClock(), max_messages=100, auto_flush=False
    )

    try:
        writer.append("ticker", frames["ticker"])
        writer.flush()
        first = convert_journal(lake, writer.path, KALSHI_WS_TABLES)
        assert first.rows == {"ws_ticker": 1}

        writer.append("ticker", frames["ticker"])
        writer.flush()
        second = convert_journal(lake, writer.path, KALSHI_WS_TABLES)
        assert second.rows == {"ws_ticker": 2}

        seg = lake.processed_dir("kalshi", "ws_ticker") / f"part-{writer.connection_id}.parquet"
        table = pq.read_table(seg)
        assert table.num_rows == 2
        assert table["conn_seq"].to_pylist() == [1, 2]
    finally:
        writer.close()


def test_torn_tail_converts_good_prefix_and_reports_torn_bytes(tmp_path: Path) -> None:
    lake = LakeConfig(home=tmp_path)
    frames = _kalshi_frames()
    writer = MarketJournalWriter(lake, "kalshi", clock=_FakeClock(), max_messages=1)
    writer.append("ticker", frames["ticker"])
    writer.append("trade", frames["trade"])
    writer.close()

    good_size = writer.path.stat().st_size
    writer.path.write_bytes(writer.path.read_bytes() + b"\xde\xad\xbe\xef" * 4)

    report = convert_journal(lake, writer.path, KALSHI_WS_TABLES)
    assert report.good_bytes == good_size
    assert report.torn_bytes == 16
    assert report.rows == {"ws_ticker": 1, "ws_trades": 1}


def test_header_only_journal_creates_no_folders_and_removes_stale_segment(tmp_path: Path) -> None:
    lake = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(lake, "polymarket", clock=_FakeClock())
    writer.close()

    stale_dir = lake.processed_dir("polymarket", "ws_sports", create=True)
    stale_file = stale_dir / f"part-{writer.connection_id}.parquet"
    stale_file.write_bytes(b"stale")

    report = convert_journal(lake, writer.path, POLYMARKET_WS_TABLES)
    assert report.rows == {}
    assert report.skipped == {"header": 1}
    assert not stale_file.exists()
    assert not lake.processed_dir("polymarket", "ws_price_changes").exists()
    assert not lake.processed_dir("polymarket", "ws_book_snapshots").exists()


def test_bad_cell_goes_to_quarantine_and_rest_converts(tmp_path: Path) -> None:
    lake = LakeConfig(home=tmp_path)
    quarantine = Quarantine(QuarantineConfig(base_dir=tmp_path))
    frames = _kalshi_frames()
    bad_ticker = json.dumps(
        {
            "type": "ticker",
            "sid": 1,
            "sending_ts_ms": 1795054881293,
            "msg": {"market_id": "m1", "price_dollars": "not-a-float", "ts_ms": 1795054881215},
        }
    ).encode("utf-8")

    writer = MarketJournalWriter(lake, "kalshi", clock=_FakeClock(), max_messages=1)
    writer.append("ticker", bad_ticker)
    writer.append("ticker", frames["ticker"])
    writer.close()

    report = convert_journal(lake, writer.path, KALSHI_WS_TABLES, quarantine=quarantine)
    assert report.rejected == 1
    assert report.rows == {"ws_ticker": 1}

    q_files = list(quarantine.config.quarantine_dir.rglob("*.jsonl"))
    assert len(q_files) == 1
    entries = [
        json.loads(line) for line in q_files[0].read_text(encoding="utf-8").splitlines() if line
    ]
    assert len(entries) == 1
    assert entries[0]["source"] == "kalshi"
    assert "price_dollars" in entries[0]["reason"]


def test_duckdb_view_sees_rows_while_second_writer_exists(tmp_path: Path) -> None:
    lake = LakeConfig(home=tmp_path)
    frames = _kalshi_frames()
    clock = _FakeClock()

    w1 = MarketJournalWriter(lake, "kalshi", clock=clock, max_messages=1)
    w1.append("ticker", frames["ticker"])
    w1.close()
    convert_journal(lake, w1.path, KALSHI_WS_TABLES)

    w2 = MarketJournalWriter(lake, "kalshi", clock=clock, max_messages=100, auto_flush=False)
    try:
        w2.append("ticker", frames["ticker"])
        w2.flush()
        with BaseballDatabase(db_path=":memory:", cache_config=lake).session() as con:
            count_before = con.execute("SELECT COUNT(*) FROM kalshi_ws_ticker").fetchone()
            assert count_before == (1,)

            convert_journal(lake, w2.path, KALSHI_WS_TABLES)
            count_after = con.execute("SELECT COUNT(*) FROM kalshi_ws_ticker").fetchone()
            assert count_after == (2,)
    finally:
        w2.close()


def test_convert_all_filters_by_date_and_isolates_unreadable_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = LakeConfig(home=tmp_path)
    frames = _kalshi_frames()

    day1_clock = _FakeClock(start_us=1_795_000_000_000_000)  # 2026-11-18 UTC
    day2_clock = _FakeClock(start_us=1_795_100_000_000_000)  # 2026-11-19 UTC

    w1 = MarketJournalWriter(lake, "kalshi", clock=day1_clock, max_messages=1)
    w1.append("ticker", frames["ticker"])
    w1.close()

    w2_good = MarketJournalWriter(lake, "kalshi", clock=day2_clock, max_messages=1)
    w2_good.append("trade", frames["trade"])
    w2_good.close()

    w2_bad = MarketJournalWriter(lake, "kalshi", clock=day2_clock, max_messages=1)
    w2_bad.append("ticker", frames["ticker"])
    w2_bad.close()

    date1 = w1.path.parent.name
    date2 = w2_good.path.parent.name
    assert date1 != date2

    day1_reports = convert_all(lake, "kalshi", date=date1)
    assert [r.journal for r in day1_reports] == [w1.path]
    assert day1_reports[0].rows == {"ws_ticker": 1}
    assert day1_reports[0].error is None

    import baseballpy.core.marketsegments as seg_mod

    real_read = seg_mod.read_market_journal

    def flaky_read(path: Path) -> tuple[list[object], int]:
        if path == w2_bad.path:
            raise OSError("unreadable journal")
        return real_read(path)  # type: ignore[return-value]

    monkeypatch.setattr(seg_mod, "read_market_journal", flaky_read)

    all_reports = convert_all(lake, "kalshi")
    assert len(all_reports) == 3
    by_path = {r.journal: r for r in all_reports}
    assert by_path[w1.path].error is None
    assert by_path[w2_good.path].rows == {"ws_trades": 1}
    assert by_path[w2_good.path].error is None
    assert by_path[w2_bad.path].error == "OSError: unreadable journal"
    assert list((lake.raw_root / "kalshi" / MARKET_WS_DIRNAME).rglob("*.journal.zst"))


def test_many_bad_frames_make_one_quarantine_file_and_chunks_do_not_change_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import baseballpy.core.marketsegments as segments

    lake = LakeConfig(home=tmp_path)
    writer = MarketJournalWriter(lake, "kalshi", max_messages=1)
    good = _kalshi_frames()["ticker"]
    bad = json.dumps(
        {"type": "ticker", "sid": 1, "msg": {"market_ticker": "T", "price_dollars": "abc"}}
    ).encode()
    for i in range(7):
        writer.append("ticker", good if i % 2 == 0 else bad)
    writer.close()
    quarantine = Quarantine(
        QuarantineConfig(base_dir=tmp_path, quarantine_dir_override=lake.quarantine_root)
    )

    whole = convert_journal(lake, writer.path, KALSHI_WS_TABLES, quarantine=quarantine)
    first = pq.read_table(next(lake.processed_dir("kalshi", "ws_ticker").glob("*.parquet")))
    monkeypatch.setattr(segments, "CHUNK_RECORDS", 2)
    chunked = convert_journal(lake, writer.path, KALSHI_WS_TABLES, quarantine=quarantine)
    second = pq.read_table(next(lake.processed_dir("kalshi", "ws_ticker").glob("*.parquet")))

    assert whole.rows == chunked.rows and whole.rejected == chunked.rejected == 3
    assert first.equals(second)
    files = list(lake.quarantine_root.rglob("*.jsonl"))
    assert len(files) == 2  # one per run, not one per bad frame (3 + 3)
    assert sum(len(f.read_text(encoding="utf-8").splitlines()) for f in files) == 6
