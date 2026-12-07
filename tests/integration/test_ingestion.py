"""End-to-end ingestion test against TimescaleDB.

Builds a synthetic Dukascopy-shaped parquet in `tmp_path`, runs the full
`IngestionPipeline` against the real DB started by docker-compose, and
verifies the resulting bars in `bars_1s`.

Skipped automatically when no DB is reachable (see
`tests/integration/conftest.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import psycopg
import pytest
from sqlalchemy.engine import Engine

from tickforge.data.ingestion import IngestionPipeline
from tickforge.data.sources.dukascopy import DukascopyParquetSource
from tickforge.exceptions import SymbolNotFoundError

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _write_dukascopy_parquet(
    path: Path,
    rows: list[tuple[datetime, float, float]],
) -> None:
    pl.DataFrame(
        {
            "timestamp": [t for t, _b, _a in rows],
            "bidPrice": [b for _t, b, _a in rows],
            "askPrice": [a for _t, _b, a in rows],
            "bidVolume": [0.00045] * len(rows),
            "askVolume": [0.00045] * len(rows),
        },
        schema={
            "timestamp": pl.Datetime("ms", "UTC"),
            "bidPrice": pl.Float64(),
            "askPrice": pl.Float64(),
            "bidVolume": pl.Float64(),
            "askVolume": pl.Float64(),
        },
    ).write_parquet(path)


@pytest.fixture
def clean_db(db_engine: Engine, raw_conn: psycopg.Connection) -> None:
    """Wipe everything we'll touch so tests don't interfere."""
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


# ─── happy path ──────────────────────────────────────────────────────────────


async def test_dukascopy_ingest_end_to_end(
    tmp_path: Path,
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    """Full path: synthetic parquet → ingestion → bars_1s rows present.

    Two seconds of ticks at 10 ticks/sec → expect two 1s bars with
    tick_count=10 each, NULL volume (Dukascopy → mid price, no volume).
    """
    symbol_id = _register_symbol(raw_conn, "NQ_100")

    # Build 2 seconds of ticks: 10 ticks/sec, prices ramping.
    sym_dir = tmp_path / "NQ_100"
    sym_dir.mkdir()
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    rows = []
    for s in range(2):
        for i in range(10):
            t = base + timedelta(seconds=s, milliseconds=100 * i)
            bid = 17500.0 + s + 0.1 * i
            ask = bid + 0.5
            rows.append((t, bid, ask))
    _write_dukascopy_parquet(sym_dir / "2024-06-01.parquet", rows)

    pipeline = IngestionPipeline()
    source = DukascopyParquetSource(tmp_path)
    stats = await pipeline.ingest(
        source,
        "NQ_100",
        datetime(2024, 6, 1, tzinfo=UTC),
        datetime(2024, 6, 2, tzinfo=UTC),
    )

    assert stats.ticks_read == 20
    assert stats.bars_inserted == 2
    assert stats.bars_skipped == 0

    with raw_conn.cursor() as cur:
        cur.execute(
            "SELECT time, tick_count, volume, vwap FROM bars_1s WHERE symbol_id=%s ORDER BY time",
            (symbol_id,),
        )
        result = cur.fetchall()

    assert len(result) == 2
    # First bar at base, ten ticks, no volume info (Dukascopy)
    assert result[0][0] == base
    assert result[0][1] == 10  # tick_count
    assert result[0][2] is None  # volume — NULL because Dukascopy has no real volume
    assert result[0][3] is None  # vwap — NULL since volume NULL


async def test_ingest_is_idempotent_by_default(
    tmp_path: Path,
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    """Re-ingesting the same data: second run skips everything."""
    _register_symbol(raw_conn, "NQ_100")

    sym_dir = tmp_path / "NQ_100"
    sym_dir.mkdir()
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    rows = [(base + timedelta(milliseconds=100 * i), 17500.0, 17500.5) for i in range(5)]
    _write_dukascopy_parquet(sym_dir / "2024-06-01.parquet", rows)

    pipeline = IngestionPipeline()
    source = DukascopyParquetSource(tmp_path)

    first = await pipeline.ingest(
        source,
        "NQ_100",
        datetime(2024, 6, 1, tzinfo=UTC),
        datetime(2024, 6, 2, tzinfo=UTC),
    )
    assert first.bars_inserted == 1
    assert first.bars_skipped == 0

    second = await pipeline.ingest(
        source,
        "NQ_100",
        datetime(2024, 6, 1, tzinfo=UTC),
        datetime(2024, 6, 2, tzinfo=UTC),
    )
    # Same bars again — all skipped
    assert second.bars_inserted == 0
    assert second.bars_skipped == 1


async def test_replace_flag_updates_existing_bars(
    tmp_path: Path,
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    """`--replace` does a per-row UPSERT — existing rows are updated, not deleted."""
    symbol_id = _register_symbol(raw_conn, "NQ_100")

    sym_dir = tmp_path / "NQ_100"
    sym_dir.mkdir()
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    _write_dukascopy_parquet(
        sym_dir / "2024-06-01.parquet",
        [(base, 17500.0, 17500.5)],
    )

    # First ingest: price 17500.0
    await IngestionPipeline().ingest(
        source := DukascopyParquetSource(tmp_path),
        "NQ_100",
        datetime(2024, 6, 1, tzinfo=UTC),
        datetime(2024, 6, 2, tzinfo=UTC),
    )

    # Rewrite the parquet with different prices.
    _write_dukascopy_parquet(
        sym_dir / "2024-06-01.parquet",
        [(base, 17999.0, 17999.5)],
    )
    stats = await IngestionPipeline(replace=True).ingest(
        source,
        "NQ_100",
        datetime(2024, 6, 1, tzinfo=UTC),
        datetime(2024, 6, 2, tzinfo=UTC),
    )

    # ON CONFLICT DO UPDATE counts as an "insert" in postgres command tag.
    assert stats.bars_inserted == 1

    with raw_conn.cursor() as cur:
        cur.execute("SELECT close FROM bars_1s WHERE symbol_id=%s", (symbol_id,))
        row = cur.fetchone()
        assert row is not None
        # Updated to the new mid price
        assert float(row[0]) == pytest.approx(17999.25)


async def test_symbol_not_found_error_has_actionable_message(
    tmp_path: Path,
    clean_db: None,
    raw_conn: psycopg.Connection,
) -> None:
    sym_dir = tmp_path / "NQ_100"
    sym_dir.mkdir()
    _write_dukascopy_parquet(
        sym_dir / "2024-06-01.parquet",
        [(datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC), 17500.0, 17500.5)],
    )

    pipeline = IngestionPipeline()
    source = DukascopyParquetSource(tmp_path)
    with pytest.raises(SymbolNotFoundError) as exc_info:
        await pipeline.ingest(
            source,
            "NQ_100",
            datetime(2024, 6, 1, tzinfo=UTC),
            datetime(2024, 6, 2, tzinfo=UTC),
        )
    msg = str(exc_info.value)
    assert "tickforge symbols add NQ_100" in msg
    assert "# requested by source: dukascopy" in msg
