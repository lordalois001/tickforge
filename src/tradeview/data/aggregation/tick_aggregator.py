"""Tick → 1s-Bar aggregation (batch via Polars + incremental for live streams).

Per CLAUDE.md → Architektur-Invarianten → Tick-Aggregation:
* One implementation serves batch (historic) and incremental (live) use cases.
* Output semantics are identical in both modes — guaranteed by the equivalence
  test in `tests/unit/data/aggregation/test_tick_aggregator.py`.
* 1s bars are the smallest persisted unit; higher timeframes are TimescaleDB
  continuous aggregates, not Python work.

Effective price (used for OHLC and VWAP): `last_price` if not None, else the
quote midpoint `(bid + ask) / 2`. Ticks where neither is available are dropped.

NULL propagation (CLAUDE.md → Volumen-Semantik): ``None`` means *unknown*, not
zero.

* `volume` and `vwap` are NULL whenever any tick in the second lacks
  `last_volume` — we cannot honestly sum what we don't know.
* `buy_volume` / `sell_volume` are only populated when *every* tick has an
  `aggressor_side` and a `last_volume`. Any gap → both NULL.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import polars as pl

from tradeview.data.types import BAR_SCHEMA, Bar, Tick, Timeframe

__all__ = ["IncrementalAggregator", "TickAggregator"]


class TickAggregator:
    """Vectorized Polars aggregator + entry point for the incremental variant."""

    def aggregate_batch(self, ticks: pl.DataFrame) -> pl.DataFrame:
        """Aggregate a tick DataFrame to 1s bars.

        Args:
            ticks: DataFrame in `TICK_SCHEMA`. May contain multiple symbols.

        Returns:
            DataFrame in `BAR_SCHEMA` with one row per (symbol, second).
            Empty input → empty output (with the proper schema).
        """
        if ticks.height == 0:
            return pl.DataFrame(schema=BAR_SCHEMA)

        # Compute the effective price per tick. If we can't produce one, drop
        # the row — a tick without any price information is useless to OHLC.
        df = ticks.with_columns(
            price=pl.when(pl.col("last_price").is_not_null())
            .then(pl.col("last_price"))
            .otherwise(
                pl.when(pl.col("bid").is_not_null() & pl.col("ask").is_not_null())
                .then((pl.col("bid") + pl.col("ask")) / 2)
                .otherwise(None)
            ),
        ).filter(pl.col("price").is_not_null())

        if df.height == 0:
            return pl.DataFrame(schema=BAR_SCHEMA)

        # `group_by_dynamic` needs the index column sorted within each group.
        df = df.sort("symbol", "time")

        # Convenience aliases for the conditionals below.
        vol = pl.col("last_volume")
        side = pl.col("aggressor_side")
        # NULL float literal to make `then(None)` type-stable across polars versions.
        null_f = pl.lit(None, dtype=pl.Float64)

        agg = df.group_by_dynamic("time", every="1s", group_by="symbol").agg(
            pl.col("price").first().alias("open"),
            pl.col("price").max().alias("high"),
            pl.col("price").min().alias("low"),
            pl.col("price").last().alias("close"),
            pl.len().cast(pl.Int64).alias("tick_count"),
            # volume: NULL if any tick lacks last_volume, else sum.
            pl.when(vol.is_null().any()).then(null_f).otherwise(vol.sum()).alias("volume"),
            # vwap: same null condition + protect against /0.
            pl.when(vol.is_null().any() | (vol.sum() == 0))
            .then(null_f)
            .otherwise((pl.col("price") * vol).sum() / vol.sum())
            .alias("vwap"),
            # buy_volume / sell_volume: NULL unless every tick has aggressor_side
            # AND every tick has last_volume.
            pl.when(side.is_null().any() | vol.is_null().any())
            .then(null_f)
            .otherwise(pl.when(side == "buy").then(vol).otherwise(0).sum())
            .alias("buy_volume"),
            pl.when(side.is_null().any() | vol.is_null().any())
            .then(null_f)
            .otherwise(pl.when(side == "sell").then(vol).otherwise(0).sum())
            .alias("sell_volume"),
        )

        return (
            agg.with_columns(timeframe=pl.lit(Timeframe.S1.value))
            .select(list(BAR_SCHEMA.keys()))
            .cast(BAR_SCHEMA)  # type: ignore[arg-type]
        )

    @staticmethod
    def iter_bars(bars: pl.DataFrame) -> Iterator[Bar]:
        """Convert a bar DataFrame to `Bar` dataclass instances.

        Used at boundaries where dataclass identity is more convenient than a
        DataFrame row (e.g. backtest event loop, replay).
        """
        for row in bars.iter_rows(named=True):
            yield Bar(
                time=row["time"],
                symbol=row["symbol"],
                timeframe=Timeframe(row["timeframe"]),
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

    @classmethod
    def incremental(cls, symbol: str) -> IncrementalAggregator:
        """Build a stateful per-symbol aggregator for live tick streams."""
        return IncrementalAggregator(symbol=symbol)


def _floor_second(t: datetime) -> datetime:
    return t.replace(microsecond=0)


@dataclass(slots=True)
class _BucketState:
    """Running state for one 1s bucket."""

    bucket: datetime
    open: float
    high: float
    low: float
    close: float
    sum_volume: float = 0.0
    has_null_volume: bool = False
    sum_price_volume: float = 0.0
    sum_buy_volume: float = 0.0
    sum_sell_volume: float = 0.0
    has_null_side: bool = False
    tick_count: int = 0

    def add(self, price: float, volume: float | None, side: str | None) -> None:
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price
        self.tick_count += 1
        if volume is None:
            self.has_null_volume = True
        else:
            self.sum_volume += volume
            self.sum_price_volume += price * volume
            if side == "buy":
                self.sum_buy_volume += volume
            elif side == "sell":
                self.sum_sell_volume += volume
        if side is None:
            self.has_null_side = True

    def to_bar(self, symbol: str) -> Bar:
        volume = None if self.has_null_volume else self.sum_volume
        vwap: float | None
        if self.has_null_volume or self.sum_volume == 0:
            vwap = None
        else:
            vwap = self.sum_price_volume / self.sum_volume
        if self.has_null_volume or self.has_null_side:
            buy_v: float | None = None
            sell_v: float | None = None
        else:
            buy_v = self.sum_buy_volume
            sell_v = self.sum_sell_volume
        return Bar(
            time=self.bucket,
            symbol=symbol,
            timeframe=Timeframe.S1,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=volume,
            tick_count=self.tick_count,
            buy_volume=buy_v,
            sell_volume=sell_v,
            vwap=vwap,
        )


@dataclass(slots=True)
class IncrementalAggregator:
    """Per-symbol stateful aggregator. One Tick in, at most one Bar out.

    `update(tick)` returns a Bar when the tick crosses into a new 1s bucket
    (the *previous* bucket is then complete). `close()` flushes the still-open
    bucket at end-of-stream.

    Time must be UTC and monotonically non-decreasing. Ticks for a foreign
    symbol or with a non-monotonic time raise `ValueError` — caller error,
    not a recoverable runtime condition.
    """

    symbol: str
    _state: _BucketState | None = field(default=None, init=False)
    _last_time: datetime | None = field(default=None, init=False)

    def update(self, tick: Tick) -> Bar | None:
        if tick.symbol != self.symbol:
            raise ValueError(
                f"symbol mismatch: aggregator is for {self.symbol!r}, got {tick.symbol!r}"
            )
        if self._last_time is not None and tick.time < self._last_time:
            raise ValueError(
                f"non-monotonic time: {tick.time.isoformat()} < {self._last_time.isoformat()}"
            )
        self._last_time = tick.time

        # Compute effective price; drop the tick if neither last_price nor a
        # full quote is available.
        price: float | None
        if tick.last_price is not None:
            price = tick.last_price
        elif tick.bid is not None and tick.ask is not None:
            price = (tick.bid + tick.ask) / 2
        else:
            return None

        bucket = _floor_second(tick.time)
        emitted: Bar | None = None
        if self._state is not None and bucket != self._state.bucket:
            emitted = self._state.to_bar(self.symbol)
            self._state = None

        if self._state is None:
            self._state = _BucketState(
                bucket=bucket,
                open=price,
                high=price,
                low=price,
                close=price,
            )

        self._state.add(price, tick.last_volume, tick.aggressor_side)
        return emitted

    def close(self) -> Bar | None:
        """Flush the still-open bucket, if any."""
        if self._state is None:
            return None
        bar = self._state.to_bar(self.symbol)
        self._state = None
        return bar


def _bucket_delta() -> timedelta:
    """Return the bar duration. Currently fixed to 1 second; kept as a
    function so future configurable timeframes have a single update point."""
    return timedelta(seconds=1)
