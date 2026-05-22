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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import polars as pl
import structlog

from tradeview.backtest.event_log import EventLog
from tradeview.backtest.types import Order, OrderSide, OrderStatus, OrderType, Position
from tradeview.data.types import BAR_SCHEMA, Bar, Timeframe
from tradeview.indicators.base import Indicator, IndicatorCache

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

    def modify_sl(self, parent_order_id: int, new_sl: float) -> int: ...
    def modify_tp(self, parent_order_id: int, new_tp: float) -> int: ...

    def position(self) -> Position: ...
    def open_orders(self) -> list[Order]: ...
    def cash(self) -> float: ...
    def equity(self) -> float: ...

    def log(self) -> structlog.stdlib.BoundLogger: ...
    def state(self) -> dict[str, Any]: ...

    def indicator(
        self,
        name: str,
        *,
        timeframe: Timeframe | None = None,
        **params: Any,
    ) -> Indicator: ...


@dataclass(slots=True)
class BacktestContext:
    """Concrete `StrategyContext` for the backtest engine.

    The engine owns this object and mutates `_now`, `_history`, and the
    mark price as the event-loop advances. The strategy receives it via
    `on_bar(ctx, ...)` and sees a coherent snapshot at the moment of the
    callback.
    """

    broker: SimulatedBroker
    allowed_timeframes: Sequence[Timeframe] = ()
    """Timeframes the strategy declared. `ctx.indicator(..., timeframe=tf)`
    is rejected if `tf` is outside this set. Default empty = any (used by
    unit tests that don't go through the engine)."""
    event_log: EventLog | None = None
    """Optional `EventLog` sink. When provided, `ctx.modify_sl` / `modify_tp`
    append an `ORDER_SL_TP_UPDATED` event for replay correlation. Unit tests
    that don't care about events can leave this None."""
    _now: datetime = field(init=False, default=datetime.min)
    _history: dict[Timeframe, list[Bar]] = field(init=False, default_factory=dict)
    _last_mark_price: float = field(init=False, default=0.0)
    _state: dict[str, Any] = field(init=False, default_factory=dict)
    _logger: structlog.stdlib.BoundLogger = field(init=False, default=None)  # type: ignore[assignment]
    _indicator_cache: IndicatorCache = field(init=False, default=None)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        # Bind the logger to the symbol so every strategy log line carries
        # which run / which instrument it came from.
        self._logger = structlog.get_logger("strategy").bind(symbol=self.broker.symbol)
        self._indicator_cache = IndicatorCache(symbol=self.broker.symbol)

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
        parent_id = self.broker.submit_bracket(
            time=self._now,
            side=side,
            qty=qty,
            entry_type=entry_type,
            entry_price=entry_price,
            stop_price=stop_price,
            target_price=target_price,
        )
        # Emit a BRACKET_SUBMITTED event so Phase-5c Trade-Replay can seed
        # the SL/TP lines at the trade's initial bracket levels (without
        # this, the lines only appear once a modify event fires — and
        # the replay surface looks bracket-less for brackets that were
        # never modified). Payload mirrors the strategy-side call args.
        if self.event_log is not None:
            self.event_log.bracket_submitted(
                self._now,
                {
                    "parent_id": parent_id,
                    "side": side.value,
                    "qty": qty,
                    "entry_type": entry_type.value,
                    "entry_price": entry_price,
                    "stop_price": stop_price,
                    "target_price": target_price,
                },
            )
        return parent_id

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

    def modify_sl(self, parent_order_id: int, new_sl: float) -> int:
        """Modify the SL (STOP child) of the bracket whose entry is
        `parent_order_id`. Returns the child order id.

        The modify uses `ctx.now` as the new order time, so the existing
        matcher-eligibility filter excludes the child from the current 1s
        bar — it can fill at the new price starting from the next 1s bar
        (the broker-latency invariant, applied to modifies). Raises
        `ValueError` if the parent isn't a bracket or the SL is already
        FILLED / CANCELLED.
        """
        return self._modify_bracket_child(parent_order_id, new_stop=new_sl)

    def modify_tp(self, parent_order_id: int, new_tp: float) -> int:
        """Modify the TP (LIMIT child) of the bracket whose entry is
        `parent_order_id`. Returns the child order id.

        Same look-ahead rules as `modify_sl`.
        """
        return self._modify_bracket_child(parent_order_id, new_limit=new_tp)

    def _modify_bracket_child(
        self,
        parent_order_id: int,
        *,
        new_stop: float | None = None,
        new_limit: float | None = None,
    ) -> int:
        child_id, kind, old_price, new_price = self.broker.modify_bracket_child(
            parent_order_id,
            time=self._now,
            new_stop=new_stop,
            new_limit=new_limit,
        )
        if self.event_log is not None:
            self.event_log.order_sl_tp_updated(
                self._now,
                {
                    "parent_id": parent_order_id,
                    "child_id": child_id,
                    "kind": kind,
                    "old": old_price,
                    "new": new_price,
                },
            )
        return child_id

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

    def indicator(
        self,
        name: str,
        *,
        timeframe: Timeframe | None = None,
        **params: Any,
    ) -> Indicator:
        """Get (or create + cache) an indicator instance.

        `timeframe` defaults to the first declared timeframe; explicit
        values must be inside `strategy.timeframes` or this raises
        `ValueError` (per the strict multi-timeframe rule in
        `docs/strategy-guide.md`).
        """
        if timeframe is None:
            if not self.allowed_timeframes:
                raise ValueError(
                    "ctx.indicator: no default timeframe available - "
                    "the context was constructed without `allowed_timeframes`"
                )
            timeframe = self.allowed_timeframes[0]
        elif self.allowed_timeframes and timeframe not in self.allowed_timeframes:
            raise ValueError(
                f"ctx.indicator: timeframe {timeframe.value!r} is not declared "
                f"in Strategy.timeframes "
                f"({[t.value for t in self.allowed_timeframes]!r})"
            )
        # Lazy-prewarm: if this indicator is being instantiated mid-run,
        # replay the bars we've already seen on its timeframe through it
        # so its value reflects history exactly as if it had been live
        # since on_start. Strategies wanting deeper warm-up still declare
        # `warmup_bars`; this only fills the gap up to "now".
        cache_key = (name, frozenset(params.items()), timeframe)
        is_new = cache_key not in self._indicator_cache
        inst = self._indicator_cache.get(name, timeframe=timeframe, **params)
        if is_new:
            # Replay only into the freshly created instance so existing
            # cached indicators aren't double-fed.
            for past_bar in self._history.get(timeframe, []):
                inst.update(past_bar)
        return inst

    @property
    def indicator_cache(self) -> IndicatorCache:
        """Engine-internal hook so the engine can call `update_for_bar`
        on every closed bar. Strategies should not use this directly."""
        return self._indicator_cache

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
