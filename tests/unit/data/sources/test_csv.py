"""Tests for `tradeview.data.sources.csv.CSVSource`."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from tradeview.data.sources.base import DataSource
from tradeview.data.sources.csv import CSVSource
from tradeview.data.types import TICK_SCHEMA
from tradeview.exceptions import DataSourceError

pytestmark = pytest.mark.asyncio


def _write_csv(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


# ─── construction / protocol ─────────────────────────────────────────────────


async def test_satisfies_datasource_protocol(tmp_path: Path) -> None:
    csv = tmp_path / "t.csv"
    _write_csv(csv, "time,bid,ask\n2024-01-01T00:00:00Z,1.0,1.5\n")
    src = CSVSource(csv)
    assert isinstance(src, DataSource)
    assert src.name == "csv"


async def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(DataSourceError, match="does not exist"):
        CSVSource(tmp_path / "missing.csv")


async def test_directory_path_raises(tmp_path: Path) -> None:
    with pytest.raises(DataSourceError, match="is not a file"):
        CSVSource(tmp_path)


# ─── auto-detection ──────────────────────────────────────────────────────────


async def test_detects_mt5_tick_format_by_last_and_flags_columns(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "time,bid,ask,last,volume,flags\n"
        "2024-01-02T10:00:00,1.1000,1.1001,1.1001,2.0,6\n"
        "2024-01-02T10:00:01,1.1001,1.1002,1.1002,3.0,6\n",
    )
    src = CSVSource(csv)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert len(chunks) == 1
    df = chunks[0]
    assert df.schema == pl.Schema(TICK_SCHEMA)
    assert df.height == 2
    # MT5 'last' → last_price, 'volume' → last_volume
    assert df["last_price"].to_list() == [1.1001, 1.1002]
    assert df["last_volume"].to_list() == [2.0, 3.0]
    # The MT5 'flags' column is dropped, not surfaced.
    assert "flags" not in df.columns


async def test_generic_tick_with_bid_ask_only(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "timestamp,bid,ask\n"
        "2024-01-02T10:00:00,1.1000,1.1001\n"
        "2024-01-02T10:00:00.250,1.1001,1.1002\n",
    )
    src = CSVSource(csv)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    df = chunks[0]
    assert df.height == 2
    # No last_price column in source → NULL
    assert df["last_price"].to_list() == [None, None]
    assert df["last_volume"].to_list() == [None, None]
    assert df["aggressor_side"].to_list() == [None, None]
    assert df["bid"].to_list() == [1.1000, 1.1001]


async def test_explicit_schema_hint_bypasses_detection(tmp_path: Path) -> None:
    # MT5-shaped CSV but we force generic — the 'last' column still maps to
    # last_price because alias table is the same; this test mostly ensures
    # the schema hint is wired and doesn't crash.
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "time,bid,ask,last,volume,flags\n2024-01-02T10:00:00,1.0,1.1,1.05,1.0,0\n",
    )
    src = CSVSource(csv, schema="generic_tick")
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert chunks[0].height == 1


# ─── tagging + filtering ────────────────────────────────────────────────────


async def test_canonical_symbol_added_to_every_row(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "time,bid,ask\n2024-01-02T10:00:00,1.0,1.1\n2024-01-02T10:00:01,1.1,1.2\n",
    )
    src = CSVSource(csv)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert chunks[0]["symbol"].to_list() == ["EUR_USD", "EUR_USD"]


async def test_time_range_filter(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "time,bid,ask\n"
        "2024-01-01T23:00:00,1.0,1.1\n"
        "2024-01-02T01:00:00,2.0,2.1\n"
        "2024-01-02T05:00:00,3.0,3.1\n"
        "2024-01-03T01:00:00,4.0,4.1\n",
    )
    src = CSVSource(csv)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert chunks[0]["bid"].to_list() == [2.0, 3.0]


# ─── error cases ─────────────────────────────────────────────────────────────


async def test_missing_time_column_raises(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(csv, "bid,ask\n1.0,1.1\n")
    src = CSVSource(csv)
    with pytest.raises(DataSourceError, match="must include a time"):
        async for _ in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 2, tzinfo=UTC),
        ):
            pass


async def test_aggressor_side_passes_through(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "time,bid,ask,last,volume,side\n"
        "2024-01-02T10:00:00,1.0,1.1,1.05,2.0,buy\n"
        "2024-01-02T10:00:01,1.1,1.2,1.15,3.0,sell\n",
    )
    src = CSVSource(csv)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "ES",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    df = chunks[0]
    assert df["aggressor_side"].to_list() == ["buy", "sell"]


async def test_stream_ticks_yields_tick_objects(tmp_path: Path) -> None:
    csv = tmp_path / "ticks.csv"
    _write_csv(
        csv,
        "time,bid,ask\n2024-01-02T10:00:00,1.0,1.1\n",
    )
    src = CSVSource(csv)
    ticks = [
        t
        async for t in src.stream_ticks(
            "EUR_USD",
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert len(ticks) == 1
    assert ticks[0].symbol == "EUR_USD"
    assert ticks[0].bid == 1.0
    assert ticks[0].ask == 1.1
