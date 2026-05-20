"""StrategyContext Protocol + BacktestContext concrete implementation.

The context is the **only** API a strategy uses to interact with the world.
It exposes a read view (now, history, current_bar) and a write view (place
orders, cancel, inspect position / cash / equity). Crucially the context
does NOT carry a reference to `BarRepository` or any other DB primitive —
look-ahead is structurally impossible because there is no pathway from the
strategy to data that hasn't been observed yet.

`history(tf, n)` returns up to the last `n` closed bars of timeframe `tf`,
ending strictly before `now`. The engine maintains per-TF history buffers
and appends bars as they close, so the natural append-only structure gives
the right answer without needing explicit clamping.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import polars as pl

from tradeview.backtest.types import OrderSide, OrderType, Position
from tradeview.data.types import BAR_SCHEMA, Bar, Timeframe

if TYPE_CHECKING:
    from tradeview.backtest.broker import SimulatedBroker

__all__ = ["BacktestContext", "StrategyContext"]


@runtime_checkable
class StrategyContext(Protocol):
    """The strategy's view of the world. Read-only data + order placement."""

    @property
    def now(self) -> datetime: ...

    def history(self, timeframe: Timeframe, n: int) -> pl.DataFrame: ...
    def current_bar(self, timeframe: Timeframe) -> Bar | None: ...

    def buy(
        self,
        qty: int,
        *,
        type_: OrderType = OrderType.MARKET,
        price: float | None = None,
    ) -> int: ...

    def sell(
        self,
        qty: int,
        *,
        type_: OrderType = OrderType.MARKET,
        price: float | None = None,
    ) -> int: ...

    def submit_bracket(
        self,
        side: OrderSide,
        qty: int,
        *,
        entry_type: OrderType = OrderType.MARKET,
        entry_price: float | None = None,
        stop_price: float,
        target_price: float,
    ) -> int: ...

    def cancel(self, order_id: int) -> None: ...

    def position(self) -> Position: ...
    def cash(self) -> float: ...
    def equity(self) -> float: ...


@dataclass(slots=True)
class BacktestContext:
    """Concrete `StrategyContext` for the backtest engine.

    The engine owns this object and mutates `_now` and `_history` as the
    event-loop advances. The strategy receives it via `on_bar(ctx, ...)`
    and sees a coherent snapshot at the moment of the callback.
    """

    broker: SimulatedBroker
    _now: datetime = field(init=False, default=datetime.min)
    _history: dict[Timeframe, list[Bar]] = field(init=False, default_factory=dict)
    _last_mark_price: float = field(init=False, default=0.0)

    # ─── engine-internal hooks (not part of StrategyContext) ─────────────

    def set_clock(self, t: datetime) -> None:
        self._now = t

    def set_mark_price(self, price: float) -> None:
        self._last_mark_price = price

    def record_bar(self, bar: Bar) -> None:
        """Append a closed bar to the per-TF history."""
        self._history.setdefault(bar.timeframe, []).append(bar)

    @property
    def history_buffers(self) -> Mapping[Timeframe, list[Bar]]:
        """Read-only view of the per-TF history. Used by the engine for
        bookkeeping; strategies should not touch it."""
        return self._history

    # ─── StrategyContext: read view ──────────────────────────────────────

    @property
    def now(self) -> datetime:
        return self._now

    def history(self, timeframe: Timeframe, n: int) -> pl.DataFrame:
        """Last `n` closed bars of `timeframe`, ending strictly before `now`.

        `n` is capped by what's been observed so far in this run; asking for
        more returns fewer.
        """
        if n <= 0:
            return pl.DataFrame(schema=BAR_SCHEMA)
        bars = self._history.get(timeframe, [])
        if not bars:
            return pl.DataFrame(schema=BAR_SCHEMA)
        tail = bars[-n:]
        return _bars_to_df(tail)

    def current_bar(self, timeframe: Timeframe) -> Bar | None:
        bars = self._history.get(timeframe, [])
        return bars[-1] if bars else None

    # ─── StrategyContext: order placement ────────────────────────────────

    def buy(
        self,
        qty: int,
        *,
        type_: OrderType = OrderType.MARKET,
        price: float | None = None,
    ) -> int:
        return self.broker.place_order(
            time=self._now,
            side=OrderSide.BUY,
            qty=qty,
            type_=type_,
            limit_price=price if type_ is OrderType.LIMIT else None,
            stop_price=price if type_ is OrderType.STOP else None,
        )

    def sell(
        self,
        qty: int,
        *,
        type_: OrderType = OrderType.MARKET,
        price: float | None = None,
    ) -> int:
        return self.broker.place_order(
            time=self._now,
            side=OrderSide.SELL,
            qty=qty,
            type_=type_,
            limit_price=price if type_ is OrderType.LIMIT else None,
            stop_price=price if type_ is OrderType.STOP else None,
        )

    def submit_bracket(
        self,
        side: OrderSide,
        qty: int,
        *,
        entry_type: OrderType = OrderType.MARKET,
        entry_price: float | None = None,
        stop_price: float,
        target_price: float,
    ) -> int:
        return self.broker.submit_bracket(
            time=self._now,
            side=side,
            qty=qty,
            entry_type=entry_type,
            entry_price=entry_price,
            stop_price=stop_price,
            target_price=target_price,
        )

    def cancel(self, order_id: int) -> None:
        self.broker.cancel(order_id)

    def position(self) -> Position:
        return self.broker.position

    def cash(self) -> float:
        return self.broker.cash

    def equity(self) -> float:
        return self.broker.equity(mark_price=self._last_mark_price)


def _bars_to_df(bars: list[Bar]) -> pl.DataFrame:
    rows = [
        {
            "time": b.time,
            "symbol": b.symbol,
            "timeframe": b.timeframe.value,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "tick_count": b.tick_count,
            "buy_volume": b.buy_volume,
            "sell_volume": b.sell_volume,
            "vwap": b.vwap,
        }
        for b in bars
    ]
    return pl.DataFrame(rows, schema=BAR_SCHEMA)
