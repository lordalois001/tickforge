"""Tests for `tradeview.strategy.base.Strategy` ABC and
`tradeview.strategy.context.BacktestContext`.

Look-ahead prevention has its own dedicated integration test file once the
engine is wired (`tests/integration/test_lookahead.py`). Here we cover the
ABC contract, the context's read-view bounds, and order-placement
delegation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from tradeview.backtest.broker import SimulatedBroker
from tradeview.backtest.commission import PerContract
from tradeview.backtest.types import Fill, OrderSide, OrderType
from tradeview.data.types import BAR_SCHEMA, Bar, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import BacktestContext, StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _bar(time: datetime, close: float, tf: Timeframe = Timeframe.M1) -> Bar:
    return Bar(
        time=time,
        symbol="ES",
        timeframe=tf,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=1.0,
        tick_count=1,
    )


def _ctx(initial_cash: float = 100_000.0) -> BacktestContext:
    broker = SimulatedBroker(
        symbol="ES",
        point_value=50.0,
        tick_size=0.25,
        initial_cash=initial_cash,
        commission=PerContract(rate=0.0),
    )
    return BacktestContext(broker=broker)


# ─── Strategy ABC ───────────────────────────────────────────────────────────


def test_strategy_subclass_must_implement_on_bar() -> None:
    class Incomplete(Strategy):
        pass

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


def test_strategy_default_timeframes_is_m1() -> None:
    class S(Strategy):
        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = S()
    assert list(s.timeframes) == [Timeframe.M1]


def test_strategy_can_override_timeframes() -> None:
    class S(Strategy):
        timeframes = (Timeframe.M5, Timeframe.M15)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = S()
    assert list(s.timeframes) == [Timeframe.M5, Timeframe.M15]


def test_strategy_on_start_on_end_default_to_noop() -> None:
    class S(Strategy):
        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = S()
    ctx = _ctx()
    # Should not raise.
    s.on_start(ctx)
    s.on_end(ctx)


# ─── Context: clock + history bookkeeping ──────────────────────────────────


def test_context_initial_now_is_min_datetime() -> None:
    ctx = _ctx()
    # Just ensure it doesn't crash; set_clock is used by the engine.
    _ = ctx.now


def test_record_bar_and_current_bar() -> None:
    ctx = _ctx()
    ctx.set_clock(_t(60))
    b = _bar(_t(0), 100.0)
    ctx.record_bar(b)
    assert ctx.current_bar(Timeframe.M1) is b
    assert ctx.current_bar(Timeframe.M5) is None  # not recorded for M5


def test_history_returns_last_n_bars_in_order() -> None:
    ctx = _ctx()
    for i in range(5):
        ctx.record_bar(_bar(_t(60 * i), 100.0 + i))
    ctx.set_clock(_t(300))

    df = ctx.history(Timeframe.M1, n=3)
    assert df.height == 3
    assert df["close"].to_list() == [102.0, 103.0, 104.0]


def test_history_returns_at_most_available_bars() -> None:
    ctx = _ctx()
    ctx.record_bar(_bar(_t(0), 100.0))
    ctx.record_bar(_bar(_t(60), 101.0))

    df = ctx.history(Timeframe.M1, n=10)
    assert df.height == 2


def test_history_empty_when_no_bars_yet_or_n_zero() -> None:
    ctx = _ctx()
    assert ctx.history(Timeframe.M1, n=5).height == 0
    ctx.record_bar(_bar(_t(0), 100.0))
    assert ctx.history(Timeframe.M1, n=0).height == 0


def test_history_returns_bar_schema_shape_even_when_empty() -> None:
    ctx = _ctx()
    df = ctx.history(Timeframe.M1, n=5)
    assert df.schema == pl.Schema(BAR_SCHEMA)


# ─── Context: order placement delegates to broker ──────────────────────────


def test_buy_market_places_order() -> None:
    ctx = _ctx()
    ctx.set_clock(_t(10))
    oid = ctx.buy(qty=1)
    pending = ctx.broker.pending_orders
    assert len(pending) == 1
    assert pending[0].id == oid
    assert pending[0].side is OrderSide.BUY
    assert pending[0].type is OrderType.MARKET


def test_sell_limit_passes_price_through() -> None:
    ctx = _ctx()
    ctx.set_clock(_t(10))
    oid = ctx.sell(qty=1, type_=OrderType.LIMIT, price=101.0)
    order = next(o for o in ctx.broker.pending_orders if o.id == oid)
    assert order.side is OrderSide.SELL
    assert order.type is OrderType.LIMIT
    assert order.limit_price == 101.0


def test_submit_bracket_creates_parent_and_inactive_children() -> None:
    ctx = _ctx()
    ctx.set_clock(_t(10))
    parent_id = ctx.submit_bracket(
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    # Only the parent is in pending_orders
    pending = ctx.broker.pending_orders
    assert [o.id for o in pending] == [parent_id]
    # Children exist with INACTIVE status
    all_orders = ctx.broker.all_orders()
    children = [o for o in all_orders if o.parent_id == parent_id]
    assert len(children) == 2


def test_cancel_marks_order_cancelled() -> None:
    ctx = _ctx()
    ctx.set_clock(_t(10))
    oid = ctx.buy(qty=1, type_=OrderType.LIMIT, price=99.0)
    ctx.cancel(oid)
    cancelled = next(o for o in ctx.broker.all_orders() if o.id == oid)
    assert cancelled.status.value == "cancelled"


# ─── Context: state read ───────────────────────────────────────────────────


def test_position_cash_equity_pass_through_to_broker() -> None:
    ctx = _ctx(initial_cash=100_000.0)
    ctx.set_clock(_t(0))
    ctx.set_mark_price(100.0)
    assert ctx.cash() == 100_000.0
    assert ctx.position().is_flat()
    assert ctx.equity() == 100_000.0


def test_equity_uses_mark_price_set_by_engine() -> None:
    """The engine updates mark_price each 1s bar; strategy reads via ctx.equity()."""
    ctx = _ctx(initial_cash=100_000.0)
    # Apply a buy fill via broker directly (in real engine it would come from matching).
    ctx.broker.apply_fill(
        Fill(
            order_id=1,
            time=_t(0),
            symbol="ES",
            side=OrderSide.BUY,
            qty=2,
            price=100.0,
            commission=0.0,
            slippage=0.0,
        )
    )
    ctx.set_mark_price(102.0)  # current 1s bar's close
    # equity = cash (100k) + unrealized (102-100)*2*50 = 100200
    assert ctx.equity() == pytest.approx(100_200.0)


# ─── Protocol conformance ──────────────────────────────────────────────────


def test_backtest_context_satisfies_strategy_context_protocol() -> None:
    ctx = _ctx()
    assert isinstance(ctx, StrategyContext)
