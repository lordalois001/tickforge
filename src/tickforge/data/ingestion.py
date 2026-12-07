"""Ingestion pipeline — Source → 1s bars → TimescaleDB.

Stages, in order:

1. Resolve canonical `symbol` to its row in the `symbols` table. Missing →
   `SymbolNotFoundError` with an action-guiding `tickforge symbols add` hint
   that includes the source name so the user sees who asked.

2. For each tick chunk yielded by the source:
   a. Dedup on (time, bid, ask, last_price) — same-millisecond identical
      ticks are joined to one row. Sources occasionally repeat boundary
      rows across files (Dukascopy at day-rollover), so this is cheap
      insurance.
   b. Aggregate to 1s bars via `TickAggregator.aggregate_batch`.
   c. Gap-detect: log any contiguous bar series with a gap >
      `gap_threshold` (default 10s). Non-fatal.
   d. Write to `bars_1s` via a per-chunk temp table + `INSERT … ON CONFLICT`.

Conflict policy:
* default — `ON CONFLICT (symbol_id, time) DO NOTHING` (idempotent
  re-ingest, fast).
* `replace=True` — per-row `ON CONFLICT DO UPDATE` of every aggregable
  field. Does NOT delete a range up-front — that would silently kill bars
  from other sources sharing the same symbol.

The temp-table COPY path is markedly faster than `executemany` for the
volumes we expect (≥1M rows per day per symbol).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise

import asyncpg
import polars as pl

from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.sources.base import DataSource
from tickforge.data.storage._pool import create_pool
from tickforge.exceptions import IngestionError, SymbolNotFoundError
from tickforge.logging import get_logger

__all__ = ["IngestionPipeline", "IngestionStats"]

_log = get_logger(__name__)


# Column order for INSERT INTO bars_1s — matches Migration 0002.
_BAR_COLUMNS: tuple[str, ...] = (
    "time",
    "symbol_id",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "tick_count",
    "buy_volume",
    "sell_volume",
    "vwap",
)


@dataclass(slots=True)
class IngestionStats:
    """Aggregate counts across one `IngestionPipeline.ingest` call."""

    ticks_read: int = 0
    ticks_after_dedup: int = 0
    bars_produced: int = 0
    bars_inserted: int = 0
    bars_skipped: int = 0  # existed already and we didn't --replace
    gaps_detected: int = 0
    gap_details: list[tuple[datetime, datetime]] = field(default_factory=list)


class IngestionPipeline:
    """Orchestrates Source → bars_1s ingest for one symbol at a time."""

    def __init__(
        self,
        *,
        replace: bool = False,
        gap_threshold_seconds: int = 10,
        aggregator: TickAggregator | None = None,
    ) -> None:
        self._replace = replace
        self._gap_threshold_seconds = gap_threshold_seconds
        self._aggregator = aggregator or TickAggregator()

    async def ingest(
        self,
        source: DataSource,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> IngestionStats:
        """Ingest ticks from `source` for `symbol` in `[start, end)`.

        Returns aggregate stats; raises `SymbolNotFoundError` if the canonical
        symbol isn't registered yet, `IngestionError` on DB or pipeline
        failures.
        """
        stats = IngestionStats()
        log = _log.bind(symbol=symbol, source=source.name)
        log.info(
            "ingest.start", start=start.isoformat(), end=end.isoformat(), replace=self._replace
        )

        try:
            # numeric_as_float=False so COPY's binary path keeps working.
            pool = await create_pool(min_size=1, max_size=2, numeric_as_float=False)
        except Exception as exc:
            raise IngestionError(f"could not connect to database: {exc}") from exc

        try:
            async with pool.acquire() as conn:
                symbol_id = await _resolve_symbol_id(conn, symbol, source.name)
                async for tick_chunk in source.stream_ticks_batch(symbol, start, end):
                    await self._process_chunk(conn, tick_chunk, symbol_id, stats, log)
        except SymbolNotFoundError:
            raise
        except IngestionError:
            raise
        except Exception as exc:
            raise IngestionError(f"pipeline failed: {exc}") from exc
        finally:
            await pool.close()

        log.info(
            "ingest.done",
            ticks_read=stats.ticks_read,
            bars_inserted=stats.bars_inserted,
            bars_skipped=stats.bars_skipped,
            gaps=stats.gaps_detected,
        )
        return stats

    async def _process_chunk(
        self,
        conn: asyncpg.Connection,
        ticks: pl.DataFrame,
        symbol_id: int,
        stats: IngestionStats,
        log: object,
    ) -> None:
        stats.ticks_read += ticks.height
        if ticks.height == 0:
            return

        deduped = dedup_ticks(ticks)
        stats.ticks_after_dedup += deduped.height

        bars = self._aggregator.aggregate_batch(deduped)
        stats.bars_produced += bars.height
        if bars.height == 0:
            return

        gaps = detect_gaps(bars, threshold_seconds=self._gap_threshold_seconds)
        stats.gaps_detected += len(gaps)
        stats.gap_details.extend(gaps)
        for prev_t, next_t in gaps:
            log.warning(  # type: ignore[attr-defined]
                "ingest.gap",
                prev=prev_t.isoformat(),
                next=next_t.isoformat(),
                seconds=(next_t - prev_t).total_seconds(),
            )

        inserted, skipped = await self._write_bars(conn, bars, symbol_id)
        stats.bars_inserted += inserted
        stats.bars_skipped += skipped

    async def _write_bars(
        self,
        conn: asyncpg.Connection,
        bars: pl.DataFrame,
        symbol_id: int,
    ) -> tuple[int, int]:
        records = list(bar_records(bars, symbol_id))
        if not records:
            return 0, 0

        async with conn.transaction():
            await conn.execute(
                "CREATE TEMP TABLE tmp_bars_1s ("
                "  time TIMESTAMPTZ NOT NULL,"
                "  symbol_id INTEGER NOT NULL,"
                "  open NUMERIC(20,10) NOT NULL,"
                "  high NUMERIC(20,10) NOT NULL,"
                "  low  NUMERIC(20,10) NOT NULL,"
                "  close NUMERIC(20,10) NOT NULL,"
                "  volume NUMERIC(28,10),"
                "  tick_count INTEGER,"
                "  buy_volume NUMERIC(28,10),"
                "  sell_volume NUMERIC(28,10),"
                "  vwap NUMERIC(20,10)"
                ") ON COMMIT DROP"
            )
            await conn.copy_records_to_table(
                "tmp_bars_1s", records=records, columns=list(_BAR_COLUMNS)
            )
            if self._replace:
                result = await conn.execute(
                    "INSERT INTO bars_1s "
                    "(time, symbol_id, open, high, low, close, volume, tick_count, "
                    " buy_volume, sell_volume, vwap) "
                    "SELECT time, symbol_id, open, high, low, close, volume, tick_count, "
                    "       buy_volume, sell_volume, vwap "
                    "FROM tmp_bars_1s "
                    "ON CONFLICT (symbol_id, time) DO UPDATE SET "
                    "  open = EXCLUDED.open, high = EXCLUDED.high, "
                    "  low = EXCLUDED.low, close = EXCLUDED.close, "
                    "  volume = EXCLUDED.volume, tick_count = EXCLUDED.tick_count, "
                    "  buy_volume = EXCLUDED.buy_volume, sell_volume = EXCLUDED.sell_volume, "
                    "  vwap = EXCLUDED.vwap"
                )
            else:
                result = await conn.execute(
                    "INSERT INTO bars_1s "
                    "(time, symbol_id, open, high, low, close, volume, tick_count, "
                    " buy_volume, sell_volume, vwap) "
                    "SELECT time, symbol_id, open, high, low, close, volume, tick_count, "
                    "       buy_volume, sell_volume, vwap "
                    "FROM tmp_bars_1s "
                    "ON CONFLICT (symbol_id, time) DO NOTHING"
                )
        # asyncpg returns "INSERT 0 N" — N is rows actually inserted/updated.
        n_written = int(result.split()[-1])
        return n_written, len(records) - n_written


# ─── pure helpers ────────────────────────────────────────────────────────────


def dedup_ticks(ticks: pl.DataFrame) -> pl.DataFrame:
    """Drop exact-duplicate ticks within the chunk.

    Dedup key: time + bid + ask + last_price. Two ticks at the same instant
    with the same prices are the same event for our purposes — happens at
    Dukascopy day boundaries and on retries from streaming sources.
    """
    if ticks.height == 0:
        return ticks
    return ticks.unique(subset=["time", "bid", "ask", "last_price"], keep="first")


def detect_gaps(
    bars: pl.DataFrame,
    *,
    threshold_seconds: int = 10,
) -> list[tuple[datetime, datetime]]:
    """Find pairs of consecutive bars where the gap exceeds the threshold.

    "Consecutive" is per-symbol after sorting by time. The output list is the
    actual (prev_bar.time, next_bar.time) pairs so the caller can log or
    persist them.
    """
    if bars.height < 2:
        return []
    out: list[tuple[datetime, datetime]] = []
    for sym_group in bars.partition_by("symbol", as_dict=True).values():
        times = sym_group.sort("time")["time"].to_list()
        for prev_t, next_t in pairwise(times):
            if (next_t - prev_t).total_seconds() > threshold_seconds:
                out.append((prev_t, next_t))
    return out


def bar_records(bars: pl.DataFrame, symbol_id: int) -> Iterator[tuple[object, ...]]:
    """Yield rows in `_BAR_COLUMNS` order for asyncpg `copy_records_to_table`.

    Sync iterator of tuples — that's what asyncpg accepts for COPY.
    """
    for row in bars.iter_rows(named=True):
        yield (
            row["time"],
            symbol_id,
            row["open"],
            row["high"],
            row["low"],
            row["close"],
            row["volume"],
            row["tick_count"],
            row["buy_volume"],
            row["sell_volume"],
            row["vwap"],
        )


# ─── DB helpers ──────────────────────────────────────────────────────────────


async def _resolve_symbol_id(
    conn: asyncpg.Connection,
    symbol: str,
    source_name: str,
) -> int:
    row = await conn.fetchrow("SELECT id FROM symbols WHERE symbol = $1", symbol)
    if row is None:
        raise SymbolNotFoundError(symbol, source_hint=source_name)
    return int(row["id"])
