"""Tests for `tradeview.data.sources.dukascopy.DukascopyParquetSource`.

Tests use SYNTHETIC mini-parquets in `tmp_path` (per project convention) —
they never touch the real ~/Downloads/dukascopy_data/ files.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from tradeview.data.sources.base import DataSource
from tradeview.data.sources.dukascopy import DukascopyParquetSource
from tradeview.data.types import TICK_SCHEMA
from tradeview.exceptions import DataSourceError

pytestmark = pytest.mark.asyncio


# ─── helpers ─────────────────────────────────────────────────────────────────


def _write_dukascopy_parquet(path: Path, ticks: list[tuple[datetime, float, float]]) -> None:
    """Write a parquet matching the real Dukascopy schema exactly."""
    df = pl.DataFrame(
        {
            "timestamp": [t for t, _b, _a in ticks],
            "bidPrice": [b for _t, b, _a in ticks],
            "askPrice": [a for _t, _b, a in ticks],
            "bidVolume": [0.00045] * len(ticks),
            "askVolume": [0.00045] * len(ticks),
        },
        schema={
            "timestamp": pl.Datetime("ms", "UTC"),
            "bidPrice": pl.Float64(),
            "askPrice": pl.Float64(),
            "bidVolume": pl.Float64(),
            "askVolume": pl.Float64(),
        },
    )
    df.write_parquet(path)


def _sym_dir(tmp_path: Path, symbol: str) -> Path:
    d = tmp_path / symbol
    d.mkdir()
    return d


# ─── construction / protocol ─────────────────────────────────────────────────


async def test_satisfies_datasource_protocol(tmp_path: Path) -> None:
    src = DukascopyParquetSource(tmp_path)
    assert isinstance(src, DataSource)
    assert src.name == "dukascopy"


async def test_missing_root_raises_datasource_error() -> None:
    with pytest.raises(DataSourceError, match="root does not exist"):
        DukascopyParquetSource("/this/path/does/not/exist/xyz")


async def test_missing_symbol_dir_raises_datasource_error(tmp_path: Path) -> None:
    src = DukascopyParquetSource(tmp_path)
    with pytest.raises(DataSourceError, match="symbol 'XYZ' not found"):
        async for _ in src.stream_ticks_batch(
            "XYZ", datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 1, 2, tzinfo=UTC)
        ):
            pass


# ─── schema + mapping ───────────────────────────────────────────────────────


async def test_stream_ticks_batch_emits_tick_schema(tmp_path: Path) -> None:
    sym_dir = _sym_dir(tmp_path, "NQ_100")
    base = datetime(2024, 1, 2, 0, 0, 0, tzinfo=UTC)
    _write_dukascopy_parquet(
        sym_dir / "2024-01-02.parquet",
        [
            (base, 17500.0, 17500.5),
            (base + timedelta(milliseconds=100), 17501.0, 17501.5),
        ],
    )

    src = DukascopyParquetSource(tmp_path)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "NQ_100",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.schema == pl.Schema(TICK_SCHEMA)
    assert chunk.height == 2
    # canonical symbol on every row
    assert chunk["symbol"].to_list() == ["NQ_100", "NQ_100"]


async def test_stream_ticks_batch_nullifies_last_price_volume_and_side(
    tmp_path: Path,
) -> None:
    """Per CLAUDE.md: Dukascopy has no last-trade info and no aggressor side."""
    sym_dir = _sym_dir(tmp_path, "EUR_USD")
    base = datetime(2024, 1, 2, 12, 0, 0, tzinfo=UTC)
    _write_dukascopy_parquet(sym_dir / "2024-01-02.parquet", [(base, 1.1000, 1.1001)])

    src = DukascopyParquetSource(tmp_path)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "EUR_USD",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    chunk = chunks[0]
    row = chunk.row(0, named=True)
    assert row["bid"] == 1.1000
    assert row["ask"] == 1.1001
    assert row["bid_volume"] == 0.00045
    assert row["ask_volume"] == 0.00045
    assert row["last_price"] is None
    assert row["last_volume"] is None
    assert row["aggressor_side"] is None


# ─── filtering ───────────────────────────────────────────────────────────────


async def test_files_outside_date_range_are_skipped(tmp_path: Path) -> None:
    sym_dir = _sym_dir(tmp_path, "NQ_100")
    _write_dukascopy_parquet(
        sym_dir / "2024-01-02.parquet",
        [(datetime(2024, 1, 2, 12, 0, 0, tzinfo=UTC), 100.0, 100.5)],
    )
    _write_dukascopy_parquet(
        sym_dir / "2024-02-01.parquet",
        [(datetime(2024, 2, 1, 12, 0, 0, tzinfo=UTC), 200.0, 200.5)],
    )

    src = DukascopyParquetSource(tmp_path)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "NQ_100",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 31, tzinfo=UTC),
        )
    ]
    assert len(chunks) == 1
    assert chunks[0].height == 1
    assert chunks[0]["bid"][0] == 100.0


async def test_rows_outside_time_range_are_filtered_within_file(tmp_path: Path) -> None:
    sym_dir = _sym_dir(tmp_path, "NQ_100")
    base = datetime(2024, 1, 2, 0, 0, 0, tzinfo=UTC)
    _write_dukascopy_parquet(
        sym_dir / "2024-01-02.parquet",
        [
            (base + timedelta(hours=1), 100.0, 100.5),  # in range
            (base + timedelta(hours=5), 101.0, 101.5),  # in range
            (base + timedelta(hours=23), 102.0, 102.5),  # out of range
        ],
    )

    src = DukascopyParquetSource(tmp_path)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "NQ_100",
            datetime(2024, 1, 2, 0, 30, tzinfo=UTC),
            datetime(2024, 1, 2, 10, 0, tzinfo=UTC),
        )
    ]
    chunk = chunks[0]
    assert chunk.height == 2
    assert chunk["bid"].to_list() == [100.0, 101.0]


async def test_unparseable_parquet_filename_is_skipped(tmp_path: Path) -> None:
    sym_dir = _sym_dir(tmp_path, "NQ_100")
    # A stray file with a non-date name — should be ignored, not crash.
    bad = sym_dir / "garbage-name.parquet"
    bad.write_bytes(b"not a parquet")

    src = DukascopyParquetSource(tmp_path)
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "NQ_100",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 2, tzinfo=UTC),
        )
    ]
    assert chunks == []


# ─── stream_ticks ────────────────────────────────────────────────────────────


async def test_stream_ticks_yields_tick_objects(tmp_path: Path) -> None:
    sym_dir = _sym_dir(tmp_path, "NQ_100")
    base = datetime(2024, 1, 2, 0, 0, 0, tzinfo=UTC)
    _write_dukascopy_parquet(
        sym_dir / "2024-01-02.parquet",
        [(base, 100.0, 100.5), (base + timedelta(milliseconds=100), 101.0, 101.5)],
    )

    src = DukascopyParquetSource(tmp_path)
    ticks = [
        t
        async for t in src.stream_ticks(
            "NQ_100",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert len(ticks) == 2
    assert ticks[0].symbol == "NQ_100"
    assert ticks[0].bid == 100.0
    assert ticks[0].ask == 100.5
    assert ticks[0].last_price is None
    assert ticks[0].aggressor_side is None


# ─── alternate layout: root IS the symbol dir ────────────────────────────────


async def test_root_can_be_the_symbol_directory_itself(tmp_path: Path) -> None:
    """`--path /.../NQ_100/` (without parent) should also work."""
    sym_dir = _sym_dir(tmp_path, "NQ_100")
    _write_dukascopy_parquet(
        sym_dir / "2024-01-02.parquet",
        [(datetime(2024, 1, 2, 12, 0, 0, tzinfo=UTC), 100.0, 100.5)],
    )

    src = DukascopyParquetSource(sym_dir)  # point AT the NQ_100 dir
    chunks = [
        df
        async for df in src.stream_ticks_batch(
            "NQ_100",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
    ]
    assert len(chunks) == 1
    assert chunks[0].height == 1
