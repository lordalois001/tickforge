"""Regression tests for accounting and order-handling bugs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from tickforge.backtest.broker import SimulatedBroker
from tickforge.backtest.commission import PerContract
from tickforge.backtest.matching import match_orders, stop_triggers
from tickforge.backtest.metrics import daily_equity, profit_factor, win_rate
from tickforge.backtest.slippage import FixedTickSlippage
from tickforge.backtest.types import Fill, OrderSide, OrderStatus, OrderType
from tickforge.data.types import Bar, Timeframe
from tickforge.optimization.trial import compute_cache_key

T0 = datetime(2024, 1, 2, tzinfo=UTC)


def _broker() -> SimulatedBroker:
    return SimulatedBroker(symbol="X", point_value=1.0, tick_size=0.25)


def _fill(order_id: int, side: OrderSide, qty: int, price: float, commission: float = 0.0) -> Fill:
    return Fill(
        order_id=order_id,
        time=T0,
        symbol="X",
        side=side,
        qty=qty,
        price=price,
        commission=commission,
        slippage=0.0,
    )


def _bar(open_: float, high: float, low: float, close: float) -> Bar:
    return Bar(
        time=T0,
        symbol="X",
        timeframe=Timeframe.S1,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=None,
        tick_count=1,
        buy_volume=None,
        sell_volume=None,
        vwap=None,
    )


def _bracket(broker: SimulatedBroker, side: OrderSide, qty: int) -> int:
    long = side is OrderSide.BUY
    return broker.submit_bracket(
        time=T0,
        side=side,
        qty=qty,
        entry_type=OrderType.MARKET,
        stop_price=90.0 if long else 110.0,
        target_price=110.0 if long else 90.0,
    )


def test_manual_close_cancels_stop_and_target() -> None:
    broker = _broker()
    entry = _bracket(broker, OrderSide.BUY, 1)
    broker.apply_fill(_fill(entry, OrderSide.BUY, 1, 100.0))
    close = broker.place_order(time=T0, side=OrderSide.SELL, qty=1, type_=OrderType.MARKET)

    broker.apply_fill(_fill(close, OrderSide.SELL, 1, 101.0))

    assert broker.pending_orders == []


def test_reversal_keeps_only_the_new_bracket() -> None:
    broker = _broker()
    first = _bracket(broker, OrderSide.BUY, 1)
    broker.apply_fill(_fill(first, OrderSide.BUY, 1, 100.0))
    second = _bracket(broker, OrderSide.SELL, 2)

    broker.apply_fill(_fill(second, OrderSide.SELL, 2, 100.0))

    assert {o.parent_id for o in broker.pending_orders} == {second}


def test_reversal_commission_is_counted_once() -> None:
    broker = _broker()
    broker.apply_fill(_fill(-1, OrderSide.BUY, 1, 100.0, commission=2.0))
    broker.apply_fill(_fill(-1, OrderSide.SELL, 2, 100.0, commission=4.0))
    broker.apply_fill(_fill(-1, OrderSide.BUY, 1, 100.0, commission=2.0))

    assert sum(t.net_pnl for t in broker.trades) == pytest.approx(-8.0)


def test_trade_statistics_include_commission() -> None:
    broker = _broker()
    broker.apply_fill(_fill(-1, OrderSide.BUY, 1, 100.0, commission=2.0))
    broker.apply_fill(_fill(-1, OrderSide.SELL, 1, 101.0, commission=2.0))

    assert win_rate(broker.trades) == 0.0
    assert profit_factor(broker.trades) == 0.0


@pytest.mark.parametrize("order_type", [OrderType.LIMIT, OrderType.STOP_LIMIT])
def test_limit_priced_orders_never_fill_worse_than_limit(order_type: OrderType) -> None:
    broker = _broker()
    broker.place_order(
        time=T0,
        side=OrderSide.BUY,
        qty=1,
        type_=order_type,
        limit_price=100.0,
        stop_price=99.0 if order_type is OrderType.STOP_LIMIT else None,
    )

    fills = match_orders(
        _bar(99.5, 103.0, 99.0, 102.0),
        broker.pending_orders,
        slippage=FixedTickSlippage(8),
        tick_size=0.25,
    )

    assert fills[0].price <= 100.0


def test_triggered_stop_limit_stays_a_limit() -> None:
    broker = _broker()
    oid = broker.place_order(
        time=T0,
        side=OrderSide.BUY,
        qty=1,
        type_=OrderType.STOP_LIMIT,
        stop_price=105.0,
        limit_price=104.0,
    )
    slippage = FixedTickSlippage(0)
    gap_up = _bar(106.0, 107.0, 105.0, 106.0)
    assert stop_triggers(gap_up, broker.pending_orders[0])
    assert match_orders(gap_up, broker.pending_orders, slippage=slippage, tick_size=0.25) == []
    broker.mark_stop_triggered(oid)

    # Back below the limit without touching the stop again.
    fills = match_orders(
        _bar(103.0, 103.5, 102.0, 103.0),
        broker.pending_orders,
        slippage=slippage,
        tick_size=0.25,
    )

    assert [f.price for f in fills] == [103.0]
    order = broker.get_order(oid)
    assert order is not None and order.status is OrderStatus.PENDING


def test_daily_equity_has_one_point_per_day_plus_start() -> None:
    times = [T0 + timedelta(hours=h) for h in (1, 23, 24, 25, 47)]
    curve = pl.DataFrame(
        {"time": times, "equity": [101.0, 102.0, 103.0, 104.0, 105.0]},
        schema={"time": pl.Datetime("us", "UTC"), "equity": pl.Float64()},
    )

    # The snapshot at exactly 00:00 closes the first day.
    assert daily_equity(curve, 100.0)["equity"].to_list() == [100.0, 103.0, 105.0]


def test_cache_key_depends_on_costs() -> None:
    def key(**costs: object) -> str:
        return compute_cache_key(
            strategy_name="s",
            strategy_version="1",
            symbol="X",
            start=T0,
            end=T0,
            params={},
            engine_version="1",
            initial_cash=1.0,
            **costs,  # type: ignore[arg-type]
        )

    assert key() != key(slippage=FixedTickSlippage(1))
    assert key() != key(commission=PerContract(1.0))
    assert key() != key(close_open_positions_at_end=False)


def test_partial_close_shrinks_stop_and_target() -> None:
    broker = _broker()
    entry = _bracket(broker, OrderSide.BUY, 3)
    broker.apply_fill(_fill(entry, OrderSide.BUY, 3, 100.0))

    broker.apply_fill(_fill(-1, OrderSide.SELL, 1, 101.0))

    assert [o.qty for o in broker.pending_orders] == [2, 2]


def test_partial_close_trims_the_oldest_bracket_first() -> None:
    broker = _broker()
    old = _bracket(broker, OrderSide.BUY, 1)
    broker.apply_fill(_fill(old, OrderSide.BUY, 1, 100.0))
    new = _bracket(broker, OrderSide.BUY, 1)
    broker.apply_fill(_fill(new, OrderSide.BUY, 1, 100.0))

    broker.apply_fill(_fill(-1, OrderSide.SELL, 1, 101.0))

    assert {(o.parent_id, o.qty) for o in broker.pending_orders} == {(new, 1)}
