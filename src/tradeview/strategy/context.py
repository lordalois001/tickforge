"""StrategyContext Protocol + BacktestContext concrete implementation.

The context is the **only** surface a strategy uses to interact with the
world. It exposes a read view (now, history, current_bar, last_bar) and a
write view (place orders, cancel, inspect position / cash / equity).
Crucially the context does NOT carry a reference to `BarRepository` or any
other DB primitive — look-ahead is structurally impossible because there
is no pathway from the strategy to data that hasn't been observed yet.

Per CLAUDE.md → state vs self: `ctx.state()` returns a dict that is
persistent across `on_bar` calls and serialisable for Phase-5 replay
snapshots. Strategies should put replay-relevant state there. Ephemeral
instance state (e.g. cached intermediate computations) stays on `self`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import polars as pl
import structlog

from tradeview.backtest.types import Order, OrderSide, OrderStatus, OrderType, Position
from tradeview.data.types import BAR_SCHEMA, Bar, Timeframe

if TYPE_CHECKING:
    from tradeview.backtest.broker import SimulatedBroker

__all__ = ["BacktestContext", "StrategyContext"]


@runtime_checkable
class StrategyContext(Protocol):
    """The strategy's view of the world. Read-only data + order placement."""

    @property
    def now(self) -> datetime: ...

    def symbol(self) -> str: ...
    def history(self, timeframe: Timeframe, n: int) -> pl.DataFrame: ...
    def current_bar(self, timeframe: Timeframe) -> Bar | None: ...
    def last_bar(self, timeframe: Timeframe, n: int = 0) -> Bar | None: ...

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

    def close_position(self) -> int | None: ...
    def cancel(self, order_id: int) -> None: ...
    def cancel_all(self) -> int: ...

    def position(self) -> Position: ...
    def open_orders(self) -> list[Order]: ...
    def cash(self) -> float: ...
    def equity(self) -> float: ...

    def log(self) -> structlog.stdlib.BoundLogger: ...
    def state(self) -> dict[str, Any]: ...


@dataclass(slots=True)
class BacktestContext:
    """Concrete `StrategyContext` for the backtest engine.

    The engine owns this object and mutates `_now`, `_history`, and the
    mark price as the event-loop advances. The strategy receives it via
    `on_bar(ctx, ...)` and sees a coherent snapshot at the moment of the
    callback.
    """

    broker: SimulatedBroker
    _now: datetime = field(init=False, default=datetime.min)
    _history: dict[Timeframe, list[Bar]] = field(init=False, default_factory=dict)
    _last_mark_price: float = field(init=False, default=0.0)
    _state: dict[str, Any] = field(init=False, default_factory=dict)
    _logger: structlog.stdlib.BoundLogger = field(init=False, default=None)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        # Bind the logger to the symbol so every strategy log line carries
        # which run / which instrument it came from.
        self._logger = structlog.get_logger("strategy").bind(symbol=self.broker.symbol)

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

    def symbol(self) -> str:
        return self.broker.symbol

    def history(self, timeframe: Timeframe, n: int) -> pl.DataFrame:
        """Last `n` closed bars of `timeframe`, ending strictly before `now`.

        `n` is capped by what's been observed so far in this run; asking for
        more returns fewer. Non-positive `n` returns an empty frame.
        """
        if n <= 0:
            return pl.DataFrame(schema=BAR_SCHEMA)
        bars = self._history.get(timeframe, [])
        if not bars:
            return pl.DataFrame(schema=BAR_SCHEMA)
        tail = bars[-n:]
        return _bars_to_df(tail)

    def current_bar(self, timeframe: Timeframe) -> Bar | None:
        """Alias for `last_bar(tf, n=0)`. The most recent CLOSED bar."""
        return self.last_bar(timeframe, n=0)

    def last_bar(self, timeframe: Timeframe, n: int = 0) -> Bar | None:
        """The n-th-most-recent closed bar (n=0 is the latest one).

        Returns None if fewer than `n+1` bars of that timeframe have been
        observed.
        """
        bars = self._history.get(timeframe, [])
        idx = -1 - n
        if -idx > len(bars):
            return None
        return bars[idx]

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

    def close_position(self) -> int | None:
        """Submit a market order that flattens the current position.

        Returns the order id (eligible to match next 1s bar) or `None` if
        the position is already flat.
        """
        pos = self.broker.position
        if pos.is_flat():
            return None
        # Long → sell; short → buy.
        if pos.qty > 0:
            return self.sell(qty=pos.qty)
        return self.buy(qty=-pos.qty)

    def cancel(self, order_id: int) -> None:
        self.broker.cancel(order_id)

    def cancel_all(self) -> int:
        """Cancel every currently-PENDING order placed by this strategy.

        Returns the number of orders cancelled. INACTIVE bracket children
        of cancelled parents cascade automatically (see broker.cancel).
        """
        ids = [o.id for o in self.broker.pending_orders]
        for oid in ids:
            self.broker.cancel(oid)
        return len(ids)

    # ─── StrategyContext: state read ─────────────────────────────────────

    def position(self) -> Position:
        return self.broker.position

    def open_orders(self) -> list[Order]:
        """Currently-PENDING orders. INACTIVE bracket children NOT here
        (consistent with broker.pending_orders)."""
        return [o for o in self.broker.pending_orders if o.status is OrderStatus.PENDING]

    def cash(self) -> float:
        return self.broker.cash

    def equity(self) -> float:
        return self.broker.equity(mark_price=self._last_mark_price)

    # ─── StrategyContext: misc ───────────────────────────────────────────

    def log(self) -> structlog.stdlib.BoundLogger:
        """Return a structlog logger bound to this strategy / symbol.

        Use `ctx.log().info("event_name", key=val)` from strategy code so
        Phase-5 replay can correlate strategy events with the bar timeline.
        """
        return self._logger

    def state(self) -> dict[str, Any]:
        """Strategy-scoped persistent dict.

        Persists across `on_bar` calls within a single run; is reset by the
        engine at the start of every new run. Phase-5 replay serialises
        snapshots of this dict alongside the EventLog, which is why we
        keep it on the context (not `self`) — see CLAUDE.md
        → "state() vs self.foo" in the strategy guide.
        """
        return self._state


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
