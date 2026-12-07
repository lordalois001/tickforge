"""Unit tests for the pure helpers in `tickforge.data.ingestion`.

The DB write path (`IngestionPipeline.ingest` end-to-end) is covered by an
integration test against the real TimescaleDB; here we only verify the
deterministic, in-memory pieces.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl

from tickforge.data.ingestion import bar_records, dedup_ticks, detect_gaps
from tickforge.data.types import BAR_SCHEMA, TICK_SCHEMA


def _tick_df(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=TICK_SCHEMA)


def _bar_df(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


# ─── dedup_ticks ─────────────────────────────────────────────────────────────


def test_dedup_drops_identical_rows_at_same_instant() -> None:
    t = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    df = _tick_df(
        [
            {
                "time": t,
                "symbol": "ES",
                "bid": 100.0,
                "ask": 100.5,
                "last_price": None,
                "last_volume": None,
                "bid_volume": None,
                "ask_volume": None,
                "aggressor_side": None,
            },
            {
                "time": t,
                "symbol": "ES",
                "bid": 100.0,
                "ask": 100.5,
                "last_price": None,
                "last_volume": None,
                "bid_volume": None,
                "ask_volume": None,
                "aggressor_side": None,
            },
        ]
    )
    out = dedup_ticks(df)
    assert out.height == 1


def test_dedup_keeps_distinct_prices_at_same_time() -> None:
    """A real tick burst at the same ms with different prices is NOT a dup."""
    t = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    df = _tick_df(
        [
            {
                "time": t,
                "symbol": "ES",
                "bid": 100.0,
                "ask": 100.5,
                "last_price": None,
                "last_volume": None,
                "bid_volume": None,
                "ask_volume": None,
                "aggressor_side": None,
            },
            {
                "time": t,
                "symbol": "ES",
                "bid": 100.25,
                "ask": 100.75,
                "last_price": None,
                "last_volume": None,
                "bid_volume": None,
                "ask_volume": None,
                "aggressor_side": None,
            },
        ]
    )
    out = dedup_ticks(df)
    assert out.height == 2


def test_dedup_handles_empty_frame() -> None:
    df = pl.DataFrame(schema=TICK_SCHEMA)
    out = dedup_ticks(df)
    assert out.height == 0


# ─── detect_gaps ─────────────────────────────────────────────────────────────


def _bar_row(t: datetime, symbol: str = "ES") -> dict[str, object]:
    return {
        "time": t,
        "symbol": symbol,
        "timeframe": "1s",
        "open": 1.0,
        "high": 1.0,
        "low": 1.0,
        "close": 1.0,
        "volume": None,
        "tick_count": 1,
        "buy_volume": None,
        "sell_volume": None,
        "vwap": None,
    }


def test_detect_gaps_finds_the_single_jump() -> None:
    base = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bars = _bar_df(
        [
            _bar_row(base),
            _bar_row(base + timedelta(seconds=1)),
            _bar_row(base + timedelta(seconds=30)),  # 29s gap
            _bar_row(base + timedelta(seconds=31)),
        ]
    )
    gaps = detect_gaps(bars, threshold_seconds=10)
    assert len(gaps) == 1
    prev_t, next_t = gaps[0]
    assert prev_t == base + timedelta(seconds=1)
    assert next_t == base + timedelta(seconds=30)


def test_detect_gaps_respects_threshold() -> None:
    base = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bars = _bar_df(
        [
            _bar_row(base),
            _bar_row(base + timedelta(seconds=5)),  # 5s gap, under threshold
        ]
    )
    assert detect_gaps(bars, threshold_seconds=10) == []


def test_detect_gaps_handles_multiple_symbols_independently() -> None:
    base = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bars = _bar_df(
        [
            _bar_row(base, "ES"),
            _bar_row(base + timedelta(seconds=1), "ES"),
            _bar_row(base, "NQ_100"),
            _bar_row(base + timedelta(seconds=30), "NQ_100"),  # gap only here
        ]
    )
    gaps = detect_gaps(bars, threshold_seconds=10)
    assert len(gaps) == 1


def test_detect_gaps_empty_or_single_bar() -> None:
    assert detect_gaps(pl.DataFrame(schema=BAR_SCHEMA)) == []
    bars = _bar_df([_bar_row(datetime(2024, 1, 1, tzinfo=UTC))])
    assert detect_gaps(bars) == []


# ─── bar_records ─────────────────────────────────────────────────────────────


def test_bar_records_yields_tuples_in_db_column_order() -> None:
    t = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bars = _bar_df(
        [
            {
                "time": t,
                "symbol": "ES",
                "timeframe": "1s",
                "open": 100.0,
                "high": 101.0,
                "low": 99.5,
                "close": 100.5,
                "volume": 50.0,
                "tick_count": 7,
                "buy_volume": 30.0,
                "sell_volume": 20.0,
                "vwap": 100.4,
            }
        ]
    )
    records = list(bar_records(bars, symbol_id=42))
    assert len(records) == 1
    rec = records[0]
    # Order must match Migration 0002 columns: time, symbol_id, OHLC, volume,
    # tick_count, buy/sell_volume, vwap.
    assert rec[0] == t
    assert rec[1] == 42
    assert rec[2:6] == (100.0, 101.0, 99.5, 100.5)
    assert rec[6] == 50.0
    assert rec[7] == 7
    assert rec[8:10] == (30.0, 20.0)
    assert rec[10] == 100.4


def test_bar_records_passes_nulls_through() -> None:
    """NULL-propagation contract: aggregator emits NULL → pipeline preserves it."""
    t = datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC)
    bars = _bar_df(
        [
            {
                "time": t,
                "symbol": "EUR_USD",
                "timeframe": "1s",
                "open": 1.1,
                "high": 1.1,
                "low": 1.1,
                "close": 1.1,
                "volume": None,
                "tick_count": 3,
                "buy_volume": None,
                "sell_volume": None,
                "vwap": None,
            }
        ]
    )
    rec = next(iter(bar_records(bars, symbol_id=7)))
    assert rec[6] is None  # volume
    assert rec[8] is None  # buy_volume
    assert rec[9] is None  # sell_volume
    assert rec[10] is None  # vwap


def test_bar_records_empty_frame() -> None:
    assert list(bar_records(pl.DataFrame(schema=BAR_SCHEMA), symbol_id=1)) == []
