"""BarRepository — read path over `bars_1s` with on-the-fly aggregation.

Higher layers (backtest engine, replay, GUI, BarBuilder warmup) never write
SQL themselves; they ask the repository for `Bar`s or `pl.DataFrame`s and the
repository takes care of:

* Resolving canonical symbols to `symbols.id` (raises `SymbolNotFoundError`
  with an actionable hint if missing).
* For ``Timeframe.S1``: read straight from ``bars_1s``.
* For higher TFs (M1, M5, M15): **aggregate from ``bars_1s`` on-the-fly**
  via Timescale's ``time_bucket(...)``. This is the canonical source of
  truth — backtest correctness comes from the engine iterating on 1s and
  building higher-TF bars live via :class:`BarBuilder`; the GUI/chart
  read path uses the same aggregation logic so the displayed candles
  match what the engine sees byte-for-byte.
* Returning Polars DataFrames in `BAR_SCHEMA` so downstream code never
  juggles column-name differences.

The legacy continuous-aggregate tables (``bars_1m`` etc.) may still exist
in the database as a performance cache layer; they are **not** referenced
by this module. Dropping the CAGGs is a separate decision; until then
they're harmless dead tables.

Two lifecycle patterns are supported:

* External pool — caller manages it: ``repo = BarRepository(pool)``.
* Self-managed — the factory builds and owns its own pool:
  ``async with BarRepository.from_settings() as repo: ...``.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta
from itertools import pairwise
from types import TracebackType

import asyncpg
import polars as pl

from tickforge.data.storage._pool import create_pool
from tickforge.data.types import BAR_SCHEMA, AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.exceptions import SymbolNotFoundError
from tickforge.logging import get_logger

__all__ = ["BarRepository"]

_log = get_logger(__name__)


# Map Timeframe → Timescale `time_bucket` interval (as a `timedelta`).
# asyncpg encodes `timedelta` directly to Postgres `interval`; passing a
# bare string fails at the codec layer ("'str' object has no attribute
# 'days'"), and a `::interval` SQL cast doesn't help because asyncpg
# encodes the parameter on the client before sending.
# S1 is handled specially (no bucketing — direct read from bars_1s).
_BUCKET_INTERVAL: dict[Timeframe, timedelta] = {
    Timeframe.M1: timedelta(minutes=1),
    Timeframe.M5: timedelta(minutes=5),
    Timeframe.M15: timedelta(minutes=15),
}


def _interval_for(tf: Timeframe) -> timedelta:
    """Resolve the ``time_bucket`` interval ``timedelta`` for ``tf``.

    Raises ``ValueError`` if called with a timeframe the repository
    doesn't know how to aggregate. ``S1`` is rejected because the
    direct-read path applies — callers should never hit aggregation
    for the matching atom.
    """
    if tf is Timeframe.S1:
        raise ValueError("S1 is the base timeframe — read bars_1s directly, not via aggregation")
    try:
        return _BUCKET_INTERVAL[tf]
    except KeyError as exc:
        raise ValueError(f"no aggregation interval registered for {tf!r}") from exc


# ─── SQL building blocks ────────────────────────────────────────────────────


# The aggregation SELECT-list is shared by `get_bars`, `latest_bar`, and
# `tail`. Keeping it as a single string keeps the four call sites
# consistent and makes it the one place to fix if the schema evolves.
#
# VWAP aggregation: each 1s bar already carries its own VWAP, defined as
# ``sum(price * volume_of_that_tick) / sum(volume_of_that_tick)`` over
# the ticks inside that second. So ``vwap_1s * volume_1s ==
# sum(price * volume)`` over those ticks. Aggregating over a higher TF
# means summing those numerators and denominators across the bucket's
# 1s bars — i.e. ``sum(vwap * volume) / NULLIF(sum(volume), 0)``. This
# is mathematically identical to a tick-level VWAP and is what
# BarBuilder.push_bar computes via the absorb_bar path, so the engine
# and the chart agree.
_AGG_SELECT_COLUMNS = """
    time_bucket($1, time) AS time,
    first(open, time)     AS open,
    max(high)             AS high,
    min(low)              AS low,
    last(close, time)     AS close,
    sum(volume)           AS volume,
    sum(tick_count)       AS tick_count,
    sum(buy_volume)       AS buy_volume,
    sum(sell_volume)      AS sell_volume,
    sum(vwap * volume) / NULLIF(sum(volume), 0) AS vwap
"""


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

    async def data_range(self, symbol: str) -> tuple[datetime, datetime] | None:
        """First and last stored 1s bar of `symbol`, or None without data."""
        symbol_id = await self.resolve_symbol_id(symbol)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT min(time) AS first, max(time) AS last FROM bars_1s WHERE symbol_id = $1",
                symbol_id,
            )
        if row is None or row["first"] is None:
            return None
        return row["first"], row["last"]

    async def latest_bar(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        """Most-recent bar, or None if the symbol has no bars in that timeframe.

        For ``S1``: direct lookup in ``bars_1s``.
        For higher TFs: aggregate the highest-time bucket from ``bars_1s``.
        """
        symbol_id = await self.resolve_symbol_id(symbol)
        if timeframe is Timeframe.S1:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT time, open, high, low, close, "
                    "  volume, tick_count, buy_volume, sell_volume, vwap "
                    "FROM bars_1s WHERE symbol_id = $1 ORDER BY time DESC LIMIT 1",
                    symbol_id,
                )
            if row is None:
                return None
            return _row_to_bar(row, symbol=symbol, timeframe=timeframe)

        # Higher TF: bucket the entire history and pick the latest bucket.
        # Going through `tail(..., limit=1)` keeps the aggregation SQL in
        # one spot instead of duplicating it here.
        df = await self.tail(symbol, timeframe, limit=1)
        if df.height == 0:
            return None
        row = df.row(0, named=True)
        return Bar(
            time=row["time"],
            symbol=symbol,
            timeframe=timeframe,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=row["volume"],
            tick_count=row["tick_count"],
            buy_volume=row["buy_volume"],
            sell_volume=row["sell_volume"],
            vwap=row["vwap"],
        )

    async def tail(self, symbol: str, timeframe: Timeframe, limit: int) -> pl.DataFrame:
        """The most recent `limit` bars, returned in chronological (ascending) order."""
        if limit <= 0:
            return pl.DataFrame(schema=BAR_SCHEMA)
        symbol_id = await self.resolve_symbol_id(symbol)

        if timeframe is Timeframe.S1:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT time, open, high, low, close, "
                    "  volume, tick_count, buy_volume, sell_volume, vwap "
                    "FROM bars_1s WHERE symbol_id = $1 ORDER BY time DESC LIMIT $2",
                    symbol_id,
                    limit,
                )
            return _rows_to_bar_df(list(reversed(rows)), symbol=symbol, timeframe=timeframe)

        interval = _interval_for(timeframe)
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT {_AGG_SELECT_COLUMNS}
                FROM bars_1s
                WHERE symbol_id = $2
                GROUP BY time_bucket($1, time)
                ORDER BY time DESC
                LIMIT $3
                """,
                interval,
                symbol_id,
                limit,
            )
        return _rows_to_bar_df(list(reversed(rows)), symbol=symbol, timeframe=timeframe)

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
        if timeframe is Timeframe.S1:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT time FROM bars_1s "
                    "WHERE symbol_id = $1 AND time >= $2 AND time < $3 "
                    "ORDER BY time",
                    symbol_id,
                    start,
                    end,
                )
            times = [r["time"] for r in rows]
        else:
            interval = _interval_for(timeframe)
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT time_bucket($1, time) AS time
                    FROM bars_1s
                    WHERE symbol_id = $2 AND time >= $3 AND time < $4
                    GROUP BY time_bucket($1, time)
                    ORDER BY time
                    """,
                    interval,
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
        if timeframe is Timeframe.S1:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT time, open, high, low, close, "
                    "  volume, tick_count, buy_volume, sell_volume, vwap "
                    "FROM bars_1s WHERE symbol_id = $1 "
                    "  AND time >= $2 AND time < $3 "
                    "ORDER BY time",
                    symbol_id,
                    start,
                    end,
                )
            return list(rows)

        # Higher TF → time_bucket aggregation on bars_1s.
        interval = _interval_for(timeframe)
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT {_AGG_SELECT_COLUMNS}
                FROM bars_1s
                WHERE symbol_id = $2 AND time >= $3 AND time < $4
                GROUP BY time_bucket($1, time)
                ORDER BY time_bucket($1, time)
                """,
                interval,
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
