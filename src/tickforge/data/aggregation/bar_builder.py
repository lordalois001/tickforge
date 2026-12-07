"""BarBuilder — incremental higher-timeframe bars (M1, M5, M15).

Per CLAUDE.md → Daten-Layer and → Architektur-Invarianten:

* Lives in `tickforge.data.aggregation` alongside `TickAggregator`.
* Builds 1m / 5m / 15m bars from either raw ticks (live) or 1s bars
  (backtest). One inner state, two input adapters; the equivalence test in
  `tests/unit/data/aggregation/test_bar_builder.py` guarantees both paths
  produce identical output.
* 1s is the smallest persisted unit. `BarBuilder` does NOT replace
  `TickAggregator` — passing `Timeframe.S1` raises `ValueError`.
* NULL semantics match `TickAggregator`: any-NULL → NULL. We never silently
  substitute 0 for missing volume / aggressor.

Effective price from a tick = `last_price` if not None, else
`(bid + ask) / 2`. From a 1s bar we already have OHLC; we treat the bar's
OHLC as the price information for its second and accumulate volume / vwap
weighted by `bar.volume`.

VWAP roll-up: `vwap_higher = Σ (vwap_1s · volume_1s) / Σ volume_1s` —
equivalent to summing `price · volume` over all underlying ticks because
`vwap_1s · volume_1s = Σ_ticks(price · volume)` by definition.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.types import Bar, Tick, Timeframe

if TYPE_CHECKING:
    from tickforge.data.storage.repository import BarRepository

__all__ = ["BarBuilder"]


@dataclass(slots=True)
class _BucketState:
    """Running state for one open higher-timeframe bucket."""

    bucket: datetime
    open: float
    high: float
    low: float
    close: float
    tick_count: int = 0
    sum_volume: float = 0.0
    sum_pricevol: float = 0.0
    sum_buy_volume: float = 0.0
    sum_sell_volume: float = 0.0
    has_null_volume: bool = False
    has_null_side: bool = False
    has_null_tick_count: bool = False

    # ─── tick-mode update ────────────────────────────────────────────────

    def absorb_tick(self, price: float, volume: float | None, side: str | None) -> None:
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price
        self.tick_count += 1
        if volume is None:
            self.has_null_volume = True
        else:
            self.sum_volume += volume
            self.sum_pricevol += price * volume
            if side == "buy":
                self.sum_buy_volume += volume
            elif side == "sell":
                self.sum_sell_volume += volume
        if side is None:
            self.has_null_side = True

    # ─── 1s-bar-mode update ──────────────────────────────────────────────

    def absorb_bar(self, bar: Bar) -> None:
        self.high = max(self.high, bar.high)
        self.low = min(self.low, bar.low)
        self.close = bar.close
        if bar.tick_count is None:
            self.has_null_tick_count = True
        else:
            self.tick_count += bar.tick_count
        if bar.volume is None:
            self.has_null_volume = True
        else:
            self.sum_volume += bar.volume
            # Price · volume contribution: vwap·volume = Σ(price·vol) for the
            # underlying second by definition. If the 1s bar's VWAP is NULL,
            # we have no honest way to add its price·vol, so the higher-TF
            # vwap becomes NULL.
            if bar.vwap is None:
                self.has_null_volume = True
            else:
                self.sum_pricevol += bar.vwap * bar.volume
        if bar.buy_volume is None or bar.sell_volume is None:
            self.has_null_side = True
        else:
            self.sum_buy_volume += bar.buy_volume
            self.sum_sell_volume += bar.sell_volume

    # ─── emit ────────────────────────────────────────────────────────────

    def to_bar(self, symbol: str, timeframe: Timeframe) -> Bar:
        volume = None if self.has_null_volume else self.sum_volume
        vwap: float | None
        if self.has_null_volume or self.sum_volume == 0:
            vwap = None
        else:
            vwap = self.sum_pricevol / self.sum_volume
        if self.has_null_volume or self.has_null_side:
            buy_v: float | None = None
            sell_v: float | None = None
        else:
            buy_v = self.sum_buy_volume
            sell_v = self.sum_sell_volume
        tick_count: int | None = None if self.has_null_tick_count else self.tick_count
        return Bar(
            time=self.bucket,
            symbol=symbol,
            timeframe=timeframe,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=volume,
            tick_count=tick_count,
            buy_volume=buy_v,
            sell_volume=sell_v,
            vwap=vwap,
        )


def _floor_bucket(t: datetime, tf: Timeframe) -> datetime:
    """Floor a UTC datetime to the start of its `tf` bucket.

    Buckets align to the UTC epoch — `M5` buckets start at 00:00, 00:05, …,
    `M15` at 00:00, 00:15, … Same alignment as the TimescaleDB CAGGs.
    """
    secs = tf.seconds
    # Convert to seconds-since-epoch, integer-divide, multiply back.
    epoch_seconds = int(t.timestamp())
    bucket_seconds = (epoch_seconds // secs) * secs
    return (
        datetime.fromtimestamp(bucket_seconds, tz=t.tzinfo)
        if t.tzinfo
        else datetime.fromtimestamp(bucket_seconds)
    )


@dataclass(slots=True)
class BarBuilder:
    """Stateful per (symbol, timeframe) higher-timeframe bar builder.

    Two input adapters:

    * `push_tick(tick)` — live path. Returns the just-closed bar when the
      tick crosses into a new bucket, else `None`. The forming bar is
      readable via `current()`.
    * `push_bar(bar_1s)` — backtest path. Same emit semantics; the input
      must have `timeframe == Timeframe.S1`.

    `close()` force-flushes the open bucket at end-of-stream.

    `warmup(repo, now)` repopulates state from the underlying 1s bars in
    the current bucket so a restarted live process produces continuous
    output.
    """

    symbol: str
    timeframe: Timeframe
    _state: _BucketState | None = field(default=None, init=False)
    _last_event_time: datetime | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if self.timeframe is Timeframe.S1:
            raise ValueError(
                "BarBuilder is for higher timeframes only; use TickAggregator for 1s bars."
            )

    # ─── public API ──────────────────────────────────────────────────────

    def push_tick(self, tick: Tick) -> Bar | None:
        if tick.symbol != self.symbol:
            raise ValueError(
                f"symbol mismatch: BarBuilder is for {self.symbol!r}, got {tick.symbol!r}"
            )
        self._check_monotonic(tick.time)

        price = _effective_price(tick)
        if price is None:
            return None  # no price info — skip silently

        emitted = self._roll_bucket(tick.time, seed_price=price)
        assert self._state is not None
        self._state.absorb_tick(price, tick.last_volume, tick.aggressor_side)
        return emitted

    def push_bar(self, bar: Bar) -> Bar | None:
        if bar.symbol != self.symbol:
            raise ValueError(
                f"symbol mismatch: BarBuilder is for {self.symbol!r}, got {bar.symbol!r}"
            )
        if bar.timeframe is not Timeframe.S1:
            raise ValueError(f"BarBuilder.push_bar expects 1s bars, got {bar.timeframe.value}")
        self._check_monotonic(bar.time)

        emitted = self._roll_bucket(bar.time, seed_price=bar.open)
        assert self._state is not None
        self._state.absorb_bar(bar)
        return emitted

    def current(self) -> Bar | None:
        """Snapshot of the currently-forming bar, or `None` if no state."""
        if self._state is None:
            return None
        return self._state.to_bar(self.symbol, self.timeframe)

    def close(self) -> Bar | None:
        if self._state is None:
            return None
        bar = self._state.to_bar(self.symbol, self.timeframe)
        self._state = None
        return bar

    async def warmup(self, repo: BarRepository, now: datetime) -> None:
        """Recover open-bucket state by replaying underlying 1s bars.

        Fetches `bars_1s` from the start of the current bucket up to (but not
        including) `now`, then feeds them through `push_bar`. Resets any
        existing state first — `warmup` is the recovery primitive, not an
        accumulator.
        """
        bucket_start = _floor_bucket(now, self.timeframe)
        self._state = None
        self._last_event_time = None
        df = await repo.get_bars(self.symbol, Timeframe.S1, bucket_start, now)
        for bar in TickAggregator.iter_bars(df):
            self.push_bar(bar)

    # ─── internals ──────────────────────────────────────────────────────

    def _check_monotonic(self, t: datetime) -> None:
        if self._last_event_time is not None and t < self._last_event_time:
            raise ValueError(
                f"non-monotonic time: {t.isoformat()} < {self._last_event_time.isoformat()}"
            )
        self._last_event_time = t

    def _roll_bucket(self, t: datetime, *, seed_price: float) -> Bar | None:
        """Close the current bucket if `t` belongs to a new one, then make
        sure there's a fresh state seeded with this event's price/open so
        the very first `absorb_*` call sees OHLC values already in the
        right ballpark (high = max(price, price) = price, etc.).
        """
        bucket = _floor_bucket(t, self.timeframe)
        emitted: Bar | None = None
        if self._state is not None and bucket != self._state.bucket:
            emitted = self._state.to_bar(self.symbol, self.timeframe)
            self._state = None
        if self._state is None:
            self._state = _BucketState(
                bucket=bucket,
                open=seed_price,
                high=seed_price,
                low=seed_price,
                close=seed_price,
            )
        return emitted


def _effective_price(tick: Tick) -> float | None:
    if tick.last_price is not None:
        return tick.last_price
    if tick.bid is not None and tick.ask is not None:
        return (tick.bid + tick.ask) / 2
    return None
