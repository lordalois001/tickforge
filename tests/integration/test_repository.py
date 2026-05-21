"""Integration tests for `tradeview.data.storage.repository.BarRepository`.

Run against the real TimescaleDB started by docker-compose. Skipped
automatically when no DB is reachable (see `tests/integration/conftest.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import polars as pl
import psycopg
import pytest
from sqlalchemy.engine import Engine

from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import BAR_SCHEMA, Timeframe
from tradeview.exceptions import SymbolNotFoundError

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


# ─── helpers ─────────────────────────────────────────────────────────────────


@pytest.fixture
def clean_db(db_engine: Engine, raw_conn: psycopg.Connection) -> None:
    with raw_conn.cursor() as cur:
        cur.execute(
            "TRUNCATE TABLE optimizer_trials, optimizer_runs, backtest_runs, "
            "symbol_mappings, bars_1s, symbols RESTART IDENTITY CASCADE"
        )


def _register_symbol(raw_conn: psycopg.Connection, symbol: str) -> int:
    with raw_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol, asset_class, tick_size, tick_value) "
            "VALUES (%s, 'future', 0.25, 12.50) RETURNING id",
            (symbol,),
        )
        row = cur.fetchone()
        assert row is not None
        return int(row[0])


def _insert_bars_1s(
    raw_conn: psycopg.Connection,
    symbol_id: int,
    rows: list[tuple[datetime, float, float, float, float, float | None, int | None]],
) -> None:
    """rows: (time, open, high, low, close, volume_or_none, tick_count_or_none)."""
    with raw_conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO bars_1s "
            "(time, symbol_id, open, high, low, close, volume, tick_count) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            [(t, symbol_id, o, h, low_, c, v, tc) for (t, o, h, low_, c, v, tc) in rows],
        )


def _refresh_cagg(raw_conn: psycopg.Connection, view: str, start: datetime, end: datetime) -> None:
    with raw_conn.cursor() as cur:
        cur.execute(
            f"CALL refresh_continuous_aggregate('{view}', %s, %s)",
            (start, end),
        )


# ─── get_bars: bars_1s ───────────────────────────────────────────────────────


async def test_get_bars_s1_returns_bar_schema(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    _insert_bars_1s(
        raw_conn,
        sid,
        [
            (base, 100.0, 100.5, 99.5, 100.25, 10.0, 5),
            (base + timedelta(seconds=1), 100.25, 100.75, 100.0, 100.5, 12.0, 6),
        ],
    )

    async with BarRepository.from_settings() as repo:
        df = await repo.get_bars("ES", Timeframe.S1, base, base + timedelta(seconds=10))

    assert df.schema == pl.Schema(BAR_SCHEMA)
    assert df.height == 2
    assert df["symbol"].to_list() == ["ES", "ES"]
    assert df["timeframe"].to_list() == ["1s", "1s"]
    assert df["open"].to_list() == [100.0, 100.25]
    assert df["close"].to_list() == [100.25, 100.5]


async def test_get_bars_filters_by_time_range(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    _insert_bars_1s(
        raw_conn,
        sid,
        [(base + timedelta(seconds=i), 100.0, 100.0, 100.0, 100.0, None, 1) for i in range(10)],
    )

    async with BarRepository.from_settings() as repo:
        df = await repo.get_bars(
            "ES",
            Timeframe.S1,
            base + timedelta(seconds=2),
            base + timedelta(seconds=5),
        )
    # [start, end) — seconds 2, 3, 4 → 3 rows
    assert df.height == 3
    assert df["time"].to_list() == [
        base + timedelta(seconds=2),
        base + timedelta(seconds=3),
        base + timedelta(seconds=4),
    ]


async def test_get_bars_empty_range_returns_empty_dataframe_with_schema(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    _register_symbol(raw_conn, "ES")
    async with BarRepository.from_settings() as repo:
        df = await repo.get_bars(
            "ES",
            Timeframe.S1,
            datetime(2099, 1, 1, tzinfo=UTC),
            datetime(2099, 1, 2, tzinfo=UTC),
        )
    assert df.height == 0
    assert df.schema == pl.Schema(BAR_SCHEMA)


# ─── get_bars: CAGGs ─────────────────────────────────────────────────────────


async def test_get_bars_m1_reads_continuous_aggregate(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 2, 9, 30, 0, tzinfo=UTC)
    # 60 seconds of bars in the M1 bucket starting at `base`.
    _insert_bars_1s(
        raw_conn,
        sid,
        [
            (
                base + timedelta(seconds=i),
                100.0 + i * 0.01,
                100.0 + i * 0.01,
                100.0 + i * 0.01,
                100.0 + i * 0.01,
                10.0,
                1,
            )
            for i in range(60)
        ],
    )
    _refresh_cagg(raw_conn, "bars_1m", base - timedelta(minutes=1), base + timedelta(minutes=2))

    async with BarRepository.from_settings() as repo:
        df = await repo.get_bars("ES", Timeframe.M1, base, base + timedelta(minutes=2))

    assert df.schema == pl.Schema(BAR_SCHEMA)
    assert df.height == 1
    row = df.row(0, named=True)
    assert row["time"] == base
    assert row["timeframe"] == "1m"
    assert row["open"] == pytest.approx(100.0)
    assert row["close"] == pytest.approx(100.59)
    assert row["volume"] == pytest.approx(600.0)


# ─── latest_bar ──────────────────────────────────────────────────────────────


async def test_latest_bar_returns_bar_with_correct_timeframe(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    _insert_bars_1s(
        raw_conn,
        sid,
        [
            (base, 100.0, 100.0, 100.0, 100.0, 1.0, 1),
            (base + timedelta(seconds=1), 101.0, 101.0, 101.0, 101.0, 1.0, 1),
            (base + timedelta(seconds=2), 102.0, 102.0, 102.0, 102.0, 1.0, 1),
        ],
    )

    async with BarRepository.from_settings() as repo:
        bar = await repo.latest_bar("ES", Timeframe.S1)
    assert bar is not None
    assert bar.time == base + timedelta(seconds=2)
    assert bar.close == 102.0
    assert bar.timeframe is Timeframe.S1
    assert bar.symbol == "ES"


async def test_latest_bar_returns_none_when_no_bars(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    _register_symbol(raw_conn, "ES")
    async with BarRepository.from_settings() as repo:
        assert await repo.latest_bar("ES", Timeframe.S1) is None


# ─── tail ────────────────────────────────────────────────────────────────────


async def test_tail_returns_last_n_in_ascending_order(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    _insert_bars_1s(
        raw_conn,
        sid,
        [
            (base + timedelta(seconds=i), float(i), float(i), float(i), float(i), 1.0, 1)
            for i in range(10)
        ],
    )

    async with BarRepository.from_settings() as repo:
        df = await repo.tail("ES", Timeframe.S1, limit=3)

    assert df.height == 3
    assert df["close"].to_list() == [7.0, 8.0, 9.0]  # last 3 in ascending order


async def test_tail_with_zero_limit_returns_empty(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    _register_symbol(raw_conn, "ES")
    async with BarRepository.from_settings() as repo:
        df = await repo.tail("ES", Timeframe.S1, limit=0)
    assert df.height == 0
    assert df.schema == pl.Schema(BAR_SCHEMA)


# ─── gap_check ───────────────────────────────────────────────────────────────


async def test_gap_check_finds_gap_with_default_threshold(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    """Default threshold for S1 is 3s. A 10s gap must show up."""
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    times = [base, base + timedelta(seconds=1), base + timedelta(seconds=15)]
    _insert_bars_1s(
        raw_conn,
        sid,
        [(t, 1.0, 1.0, 1.0, 1.0, None, 1) for t in times],
    )

    async with BarRepository.from_settings() as repo:
        gaps = await repo.gap_check("ES", Timeframe.S1, base, base + timedelta(minutes=1))
    assert len(gaps) == 1
    prev_t, next_t = gaps[0]
    assert prev_t == base + timedelta(seconds=1)
    assert next_t == base + timedelta(seconds=15)


async def test_gap_check_threshold_scales_with_timeframe(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    """M1 default threshold = 180s. Consecutive M1 bars are not gaps."""
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 3, 9, 30, 0, tzinfo=UTC)
    # Three consecutive 1-minute buckets of bars
    _insert_bars_1s(
        raw_conn,
        sid,
        [
            (
                base + timedelta(seconds=i),
                100.0,
                100.0,
                100.0,
                100.0,
                10.0,
                1,
            )
            for i in range(180)
        ],
    )
    _refresh_cagg(raw_conn, "bars_1m", base - timedelta(minutes=1), base + timedelta(minutes=4))

    async with BarRepository.from_settings() as repo:
        gaps = await repo.gap_check("ES", Timeframe.M1, base, base + timedelta(minutes=4))
    assert gaps == []  # 60s between M1 bars is well under the 180s default


async def test_gap_check_with_explicit_threshold(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    # 1s apart — only a violation if threshold is set very low (< 1s).
    _insert_bars_1s(
        raw_conn,
        sid,
        [
            (base, 1.0, 1.0, 1.0, 1.0, None, 1),
            (base + timedelta(seconds=1), 1.0, 1.0, 1.0, 1.0, None, 1),
        ],
    )

    async with BarRepository.from_settings() as repo:
        # Custom: anything > 0s is a gap (we know they're 1s apart).
        gaps = await repo.gap_check(
            "ES",
            Timeframe.S1,
            base,
            base + timedelta(seconds=10),
            threshold_seconds=0,
        )
    assert len(gaps) == 1


# ─── symbol resolution ──────────────────────────────────────────────────────


async def test_resolve_symbol_id_raises_for_unknown_symbol(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    async with BarRepository.from_settings() as repo:
        with pytest.raises(SymbolNotFoundError):
            await repo.resolve_symbol_id("DOES_NOT_EXIST")


async def test_get_bars_propagates_symbol_not_found(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    async with BarRepository.from_settings() as repo:
        with pytest.raises(SymbolNotFoundError) as exc_info:
            await repo.get_bars(
                "MISSING",
                Timeframe.S1,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 1, 2, tzinfo=UTC),
            )
        assert "tradeview symbols add MISSING" in str(exc_info.value)


# ─── list_symbols ────────────────────────────────────────────────────────────


async def test_list_symbols_returns_empty_for_clean_db(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    async with BarRepository.from_settings() as repo:
        assert await repo.list_symbols() == []


async def test_list_symbols_returns_registered_symbols_sorted(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    # Insert out of alphabetical order to confirm we sort.
    _register_symbol(raw_conn, "NQ_100")
    _register_symbol(raw_conn, "ES")
    _register_symbol(raw_conn, "EUR_USD")
    async with BarRepository.from_settings() as repo:
        symbols = await repo.list_symbols()
    assert symbols == ["ES", "EUR_USD", "NQ_100"]


# ─── decimal-as-float codec ──────────────────────────────────────────────────


async def test_numeric_columns_are_floats_not_decimals(
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    """Pool installs the NUMERIC→float codec; reads must not surface Decimals."""
    sid = _register_symbol(raw_conn, "ES")
    base = datetime(2024, 7, 1, 9, 30, 0, tzinfo=UTC)
    _insert_bars_1s(raw_conn, sid, [(base, 100.0, 100.5, 99.5, 100.25, 10.0, 5)])
    async with BarRepository.from_settings() as repo:
        bar = await repo.latest_bar("ES", Timeframe.S1)
    assert bar is not None
    assert isinstance(bar.open, float)
    assert not isinstance(bar.open, Decimal)
