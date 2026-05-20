"""BarRepository — the read path over `bars_1s` and the continuous aggregates.

Higher layers (backtest engine, replay, GUI, BarBuilder warmup) never write
SQL themselves; they ask the repository for `Bar`s or `pl.DataFrame`s and the
repository takes care of:

* Resolving canonical symbols to `symbols.id` (raises `SymbolNotFoundError`
  with an actionable hint if missing).
* Picking the right physical table for a `Timeframe`:
    - `S1` → `bars_1s` directly (column `time`).
    - `M1` / `M5` / `M15` → `bars_1m` / `bars_5m` / `bars_15m` CAGGs
      (column `bucket`, renamed to `time` on the way out).
* Returning Polars DataFrames in `BAR_SCHEMA` shape so downstream code never
  juggles column-name differences between the storage tables.

Two lifecycle patterns are supported:

* External pool — caller manages it: ``repo = BarRepository(pool)``.
* Self-managed — the factory builds and owns its own pool:
  ``async with BarRepository.from_settings() as repo: ...``.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from itertools import pairwise
from types import TracebackType

import asyncpg
import polars as pl

from tradeview.data.storage._pool import create_pool
from tradeview.data.types import BAR_SCHEMA, AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.exceptions import SymbolNotFoundError
from tradeview.logging import get_logger

__all__ = ["BarRepository"]

_log = get_logger(__name__)


# Map Timeframe → (physical table, time column name in that table).
_TABLES: dict[Timeframe, tuple[str, str]] = {
    Timeframe.S1: ("bars_1s", "time"),
    Timeframe.M1: ("bars_1m", "bucket"),
    Timeframe.M5: ("bars_5m", "bucket"),
    Timeframe.M15: ("bars_15m", "bucket"),
}


class BarRepository:
    """Read-side access to bars across timeframes.

    Pass an `asyncpg.Pool` directly when the caller already owns one, or use
    the `from_settings()` async-context-manager factory to get a Repository
    that builds and tears down its own pool.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    def from_settings(cls) -> _RepositoryContext:
        """Return an async context manager that owns a pool built from Settings.

        Usage:
            async with BarRepository.from_settings() as repo:
                df = await repo.get_bars("ES", Timeframe.M1, start, end)
        """
        return _RepositoryContext()

    # ─── core read API ──────────────────────────────────────────────────────

    async def list_symbols(self) -> list[str]:
        """Return every registered canonical symbol, alphabetically sorted.

        Empty list if no symbols are registered yet. Used by the GUI's
        symbol selector to populate its dropdown.
        """
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("SELECT symbol FROM symbols ORDER BY symbol")
        return [row["symbol"] for row in rows]

    async def resolve_symbol_id(self, symbol: str) -> int:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT id FROM symbols WHERE symbol = $1", symbol)
        if row is None:
            raise SymbolNotFoundError(symbol)
        return int(row["id"])

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        """Return canonical symbol metadata (`SymbolInfo`).

        Raises `SymbolNotFoundError` if the symbol isn't registered.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT symbol, asset_class, tick_size, tick_value, currency, description "
                "FROM symbols WHERE symbol = $1",
                symbol,
            )
        if row is None:
            raise SymbolNotFoundError(symbol)
        return SymbolInfo(
            symbol=row["symbol"],
            asset_class=AssetClass(row["asset_class"]),
            tick_size=float(row["tick_size"]),
            tick_value=float(row["tick_value"]),
            currency=row["currency"],
            description=row["description"],
        )

    async def get_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> pl.DataFrame:
        """Bars for [start, end), sorted by time ascending, in `BAR_SCHEMA`."""
        symbol_id = await self.resolve_symbol_id(symbol)
        rows = await self._fetch_bars(symbol_id, timeframe, start, end)
        return _rows_to_bar_df(rows, symbol=symbol, timeframe=timeframe)

    async def latest_bar(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        """Most-recent bar, or None if the symbol has no bars in that timeframe."""
        symbol_id = await self.resolve_symbol_id(symbol)
        table, time_col = _TABLES[timeframe]
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {time_col} AS time, open, high, low, close, "
                f"  volume, tick_count, buy_volume, sell_volume, vwap "
                f"FROM {table} WHERE symbol_id = $1 ORDER BY {time_col} DESC LIMIT 1",
                symbol_id,
            )
        if row is None:
            return None
        return _row_to_bar(row, symbol=symbol, timeframe=timeframe)

    async def tail(self, symbol: str, timeframe: Timeframe, limit: int) -> pl.DataFrame:
        """The most recent `limit` bars, returned in chronological (ascending) order."""
        if limit <= 0:
            return pl.DataFrame(schema=BAR_SCHEMA)
        symbol_id = await self.resolve_symbol_id(symbol)
        table, time_col = _TABLES[timeframe]
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {time_col} AS time, open, high, low, close, "
                f"  volume, tick_count, buy_volume, sell_volume, vwap "
                f"FROM {table} WHERE symbol_id = $1 "
                f"ORDER BY {time_col} DESC LIMIT $2",
                symbol_id,
                limit,
            )
        # Fetched DESC; flip to chronological for downstream consumers.
        rows = list(reversed(rows))
        return _rows_to_bar_df(rows, symbol=symbol, timeframe=timeframe)

    async def gap_check(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        threshold_seconds: int | None = None,
    ) -> list[tuple[datetime, datetime]]:
        """Pairs of consecutive bar times in [start, end) whose gap exceeds the threshold.

        Default threshold is `timeframe.seconds * 3` — large enough that the
        normal between-bar interval isn't reported, small enough to catch real
        ingest gaps. Override with `threshold_seconds=...`.

        No market-hours awareness: weekends and after-hours look like gaps.
        That's a separate calendar module's responsibility.
        """
        if threshold_seconds is None:
            threshold_seconds = timeframe.seconds * 3

        symbol_id = await self.resolve_symbol_id(symbol)
        table, time_col = _TABLES[timeframe]
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {time_col} AS time FROM {table} "
                f"WHERE symbol_id = $1 AND {time_col} >= $2 AND {time_col} < $3 "
                f"ORDER BY {time_col}",
                symbol_id,
                start,
                end,
            )
        times = [r["time"] for r in rows]
        gaps: list[tuple[datetime, datetime]] = []
        for prev_t, next_t in pairwise(times):
            if (next_t - prev_t).total_seconds() > threshold_seconds:
                gaps.append((prev_t, next_t))
        return gaps

    # ─── internals ──────────────────────────────────────────────────────────

    async def _fetch_bars(
        self,
        symbol_id: int,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> list[asyncpg.Record]:
        table, time_col = _TABLES[timeframe]
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {time_col} AS time, open, high, low, close, "
                f"  volume, tick_count, buy_volume, sell_volume, vwap "
                f"FROM {table} WHERE symbol_id = $1 "
                f"  AND {time_col} >= $2 AND {time_col} < $3 "
                f"ORDER BY {time_col}",
                symbol_id,
                start,
                end,
            )
            return list(rows)


# ─── helpers ────────────────────────────────────────────────────────────────


def _rows_to_bar_df(
    rows: list[asyncpg.Record],
    *,
    symbol: str,
    timeframe: Timeframe,
) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(schema=BAR_SCHEMA)
    records = [
        {
            "time": r["time"],
            "symbol": symbol,
            "timeframe": timeframe.value,
            "open": r["open"],
            "high": r["high"],
            "low": r["low"],
            "close": r["close"],
            "volume": r["volume"],
            "tick_count": r["tick_count"],
            "buy_volume": r["buy_volume"],
            "sell_volume": r["sell_volume"],
            "vwap": r["vwap"],
        }
        for r in rows
    ]
    return pl.DataFrame(records, schema=BAR_SCHEMA)


def _row_to_bar(row: asyncpg.Record, *, symbol: str, timeframe: Timeframe) -> Bar:
    return Bar(
        time=row["time"],
        symbol=symbol,
        timeframe=timeframe,
        open=row["open"],
        high=row["high"],
        low=row["low"],
        close=row["close"],
        volume=row["volume"],
        tick_count=row["tick_count"],
        buy_volume=row["buy_volume"],
        sell_volume=row["sell_volume"],
        vwap=row["vwap"],
    )


# ─── self-managed pool context manager ──────────────────────────────────────


class _RepositoryContext(AbstractAsyncContextManager["BarRepository"]):
    """Builds an asyncpg pool on enter, closes it on exit."""

    def __init__(self) -> None:
        self._pool: asyncpg.Pool | None = None

    async def __aenter__(self) -> BarRepository:
        self._pool = await create_pool()
        return BarRepository(self._pool)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
