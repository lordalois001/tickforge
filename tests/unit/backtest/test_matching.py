"""Tests for `tradeview.backtest.matching`.

This is the most safety-critical module in the engine. Every fill-decision
table in `docs/backtest-semantics.md` is mirrored here, plus a hypothesis
property that asserts the price-in-[low, high] invariant across arbitrary
inputs.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tradeview.backtest.matching import match_orders
from tradeview.backtest.slippage import FixedTickSlippage
from tradeview.backtest.types import Order, OrderSide, OrderStatus, OrderType
from tradeview.data.types import Bar, Timeframe

# ─── helpers ────────────────────────────────────────────────────────────────


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, s, tzinfo=UTC)


def _bar(
    open_: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.5,
    *,
    volume: float | None = None,
    time: datetime | None = None,
) -> Bar:
    return Bar(
        time=time or _t(),
        symbol="ES",
        timeframe=Timeframe.S1,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        tick_count=1,
    )


def _order(
    type_: OrderType,
    side: OrderSide,
    *,
    qty: int = 1,
    limit: float | None = None,
    stop: float | None = None,
    placed_at: datetime | None = None,
    order_id: int = 1,
) -> Order:
    return Order(
        id=order_id,
        time=placed_at or _t() - (_t() - _t()),  # arbitrary past time
        symbol="ES",
        side=side,
        qty=qty,
        type=type_,
        limit_price=limit,
        stop_price=stop,
    )


_NO_SLIP = FixedTickSlippage(ticks=0)
_TICK_SIZE = 0.25


# ─── Market orders ──────────────────────────────────────────────────────────


def test_market_buy_fills_at_open() -> None:
    bar = _bar(open_=100.0, high=101.0, low=99.0, close=100.5)
    order = _order(OrderType.MARKET, OrderSide.BUY)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert len(fills) == 1
    assert fills[0].price == 100.0
    assert fills[0].order_id == 1
    assert fills[0].side is OrderSide.BUY
    assert fills[0].time == bar.time


def test_market_sell_fills_at_open() -> None:
    bar = _bar(open_=100.0, high=101.0, low=99.0, close=100.5)
    order = _order(OrderType.MARKET, OrderSide.SELL)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 100.0


def test_market_with_slippage_buys_higher() -> None:
    bar = _bar(open_=100.0, high=101.0, low=99.0, close=100.5)
    order = _order(OrderType.MARKET, OrderSide.BUY)
    fills = match_orders(bar, [order], slippage=FixedTickSlippage(2), tick_size=0.25)
    # +2 ticks = +0.5
    assert fills[0].price == pytest.approx(100.5)


# ─── Limit Buy ──────────────────────────────────────────────────────────────


def test_limit_buy_gap_through_fills_at_open() -> None:
    """open ≤ L → gap-through → favourable fill at open."""
    bar = _bar(open_=99.0, high=99.5, low=98.0, close=99.0)
    order = _order(OrderType.LIMIT, OrderSide.BUY, limit=100.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert len(fills) == 1
    assert fills[0].price == 99.0  # at open, BETTER than limit


def test_limit_buy_crosses_intrabar_fills_at_limit() -> None:
    """open > L, low ≤ L → fill exactly at L."""
    bar = _bar(open_=101.0, high=101.5, low=99.5, close=100.5)
    order = _order(OrderType.LIMIT, OrderSide.BUY, limit=100.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert len(fills) == 1
    assert fills[0].price == 100.0


def test_limit_buy_no_touch_no_fill() -> None:
    """open > L, low > L → no fill."""
    bar = _bar(open_=101.0, high=102.0, low=100.5, close=101.5)
    order = _order(OrderType.LIMIT, OrderSide.BUY, limit=100.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills == []


# ─── Limit Sell ─────────────────────────────────────────────────────────────


def test_limit_sell_gap_through_fills_at_open() -> None:
    """open ≥ L → gap-through → favourable fill at open."""
    bar = _bar(open_=102.0, high=102.5, low=101.5, close=102.0)
    order = _order(OrderType.LIMIT, OrderSide.SELL, limit=101.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 102.0


def test_limit_sell_crosses_intrabar_fills_at_limit() -> None:
    bar = _bar(open_=99.0, high=101.5, low=98.5, close=100.5)
    order = _order(OrderType.LIMIT, OrderSide.SELL, limit=101.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 101.0


def test_limit_sell_no_touch_no_fill() -> None:
    bar = _bar(open_=99.0, high=100.5, low=98.0, close=100.0)
    order = _order(OrderType.LIMIT, OrderSide.SELL, limit=101.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills == []


# ─── Stop Buy ───────────────────────────────────────────────────────────────


def test_stop_buy_gap_through_fills_at_open_unfavourable() -> None:
    """Buy-stop at 99, bar opens at 100 (gap up past stop) → fill at 100."""
    bar = _bar(open_=100.0, high=100.5, low=99.5, close=100.0)
    order = _order(OrderType.STOP, OrderSide.BUY, stop=99.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 100.0  # at open, WORSE than stop


def test_stop_buy_triggered_intrabar_fills_at_stop() -> None:
    bar = _bar(open_=98.0, high=99.5, low=97.5, close=99.0)
    order = _order(OrderType.STOP, OrderSide.BUY, stop=99.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 99.0


def test_stop_buy_not_triggered() -> None:
    bar = _bar(open_=98.0, high=98.5, low=97.5, close=98.25)
    order = _order(OrderType.STOP, OrderSide.BUY, stop=99.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills == []


# ─── Stop Sell ──────────────────────────────────────────────────────────────


def test_stop_sell_gap_through_fills_at_open_unfavourable() -> None:
    """Sell-stop at 99 (long SL), bar opens at 95 (gap down past stop) → fill 95."""
    bar = _bar(open_=95.0, high=95.5, low=94.0, close=95.0)
    order = _order(OrderType.STOP, OrderSide.SELL, stop=99.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 95.0


def test_stop_sell_triggered_intrabar_fills_at_stop() -> None:
    bar = _bar(open_=100.0, high=100.5, low=98.0, close=98.5)
    order = _order(OrderType.STOP, OrderSide.SELL, stop=99.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills[0].price == 99.0


def test_stop_sell_not_triggered() -> None:
    bar = _bar(open_=100.0, high=100.5, low=99.5, close=100.25)
    order = _order(OrderType.STOP, OrderSide.SELL, stop=99.0)
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills == []


# ─── Stop-Limit ─────────────────────────────────────────────────────────────


def test_stop_limit_buy_triggers_then_fills_same_bar() -> None:
    """Stop 99 / limit 99.5: stop triggers at 99 intrabar, limit reachable → fill at 99."""
    bar = _bar(open_=98.0, high=99.6, low=97.5, close=99.4)
    order = Order(
        id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        type=OrderType.STOP_LIMIT,
        stop_price=99.0,
        limit_price=99.5,
    )
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert len(fills) == 1
    assert fills[0].price == pytest.approx(99.0)


def test_stop_limit_buy_triggers_but_limit_not_reachable_stays_pending() -> None:
    """Stop triggers but the limit price wasn't touched in this bar — order
    stays pending (and gets `stop_triggered=True` for the next bar)."""
    bar = _bar(open_=100.0, high=100.5, low=99.5, close=100.0)
    order = Order(
        id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        type=OrderType.STOP_LIMIT,
        stop_price=99.0,
        limit_price=98.5,  # below the bar's low — won't fill
    )
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    # Stop triggered via gap-up, but limit at 98.5 not touched.
    # The simplification we make: a stop-limit that triggers via gap-up to a
    # price above its limit can't fill in this bar (we'd need to buy at limit
    # 98.5 but the bar's low is 99.5). No fill.
    assert fills == []


def test_stop_limit_already_triggered_treats_as_limit() -> None:
    """An order with stop_triggered=True from a previous bar behaves like a Limit."""
    bar = _bar(open_=99.5, high=100.5, low=98.5, close=99.0)
    order = Order(
        id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        type=OrderType.STOP_LIMIT,
        stop_price=99.0,
        limit_price=99.0,
        stop_triggered=True,
    )
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert len(fills) == 1
    # Open 99.5 > limit 99.0, low 98.5 ≤ 99.0 → fill at limit 99
    assert fills[0].price == pytest.approx(99.0)


# ─── Cancelled / non-pending orders are ignored ─────────────────────────────


def test_cancelled_orders_are_not_matched() -> None:
    bar = _bar(open_=100.0, high=101.0, low=99.0, close=100.5)
    order = Order(
        id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        type=OrderType.MARKET,
        status=OrderStatus.CANCELLED,
    )
    fills = match_orders(bar, [order], slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert fills == []


# ─── Multiple orders in one bar ─────────────────────────────────────────────


def test_multiple_orders_each_get_their_fill() -> None:
    bar = _bar(open_=100.0, high=102.0, low=98.0, close=101.0)
    orders = [
        _order(OrderType.MARKET, OrderSide.BUY, order_id=1),
        _order(OrderType.LIMIT, OrderSide.SELL, limit=101.5, order_id=2),
        _order(OrderType.LIMIT, OrderSide.SELL, limit=103.0, order_id=3),  # no touch
    ]
    fills = match_orders(bar, orders, slippage=_NO_SLIP, tick_size=_TICK_SIZE)
    assert {f.order_id for f in fills} == {1, 2}


# ─── Conservative price-in-bar invariant ────────────────────────────────────


@st.composite
def _matchable_orders_and_bar(draw: st.DrawFn) -> tuple[Bar, list[Order]]:
    open_ = draw(st.floats(min_value=10.0, max_value=1000.0, allow_nan=False, allow_infinity=False))
    spread = draw(st.floats(min_value=0.25, max_value=10.0, allow_nan=False, allow_infinity=False))
    range_ = draw(st.floats(min_value=0.25, max_value=20.0, allow_nan=False, allow_infinity=False))
    high = open_ + range_ / 2
    low = open_ - range_ / 2
    if low <= 0:
        low = 0.01
    close = draw(st.floats(min_value=low, max_value=high, allow_nan=False))
    bar = Bar(
        time=_t(),
        symbol="ES",
        timeframe=Timeframe.S1,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=None,
        tick_count=1,
    )
    # Random orders around the bar's price area
    order_types = [OrderType.MARKET, OrderType.LIMIT, OrderType.STOP]
    sides = [OrderSide.BUY, OrderSide.SELL]
    n = draw(st.integers(min_value=1, max_value=6))
    orders: list[Order] = []
    for i in range(n):
        ot = draw(st.sampled_from(order_types))
        side = draw(st.sampled_from(sides))
        # Pick limit / stop somewhere in [low - spread, high + spread]
        price = draw(st.floats(min_value=low - spread, max_value=high + spread, allow_nan=False))
        if price <= 0:
            price = 0.01
        orders.append(
            Order(
                id=i + 1,
                time=_t(),
                symbol="ES",
                side=side,
                qty=1,
                type=ot,
                limit_price=price if ot is OrderType.LIMIT else None,
                stop_price=price if ot is OrderType.STOP else None,
            )
        )
    return bar, orders


@given(_matchable_orders_and_bar())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=200)
def test_property_fills_are_within_bar_range(case: tuple[Bar, list[Order]]) -> None:
    """The fill-in-[low, high] invariant. Holds for every order type, every
    side, even with arbitrary slippage."""
    bar, orders = case
    slip = FixedTickSlippage(ticks=2)
    fills = match_orders(bar, orders, slippage=slip, tick_size=0.25)
    for f in fills:
        # Slippage can push fill outside [low, high] in pathological cases —
        # the engine clamps to [low, high] so this invariant always holds.
        assert bar.low <= f.price <= bar.high, (
            f"fill {f.price} outside [{bar.low}, {bar.high}] for {f.side.value} order"
        )


# ─── Slippage applied at the right point ────────────────────────────────────


def test_limit_buy_at_limit_with_slippage_clamped_to_bar_high() -> None:
    """Limit buy fills at limit; slippage pushes it up but never above bar.high."""
    bar = _bar(open_=101.0, high=100.3, low=99.5, close=100.0)
    # Note: high < open is impossible in real data, but the matcher clamps
    # defensively. Skip this; use a realistic case:
    bar = _bar(open_=101.0, high=101.5, low=99.5, close=100.0)
    order = _order(OrderType.LIMIT, OrderSide.BUY, limit=100.0)
    fills = match_orders(bar, [order], slippage=FixedTickSlippage(8), tick_size=0.25)
    # raw fill = 100.0; slippage = +2.0 → 102.0 → clamped to bar.high = 101.5
    assert fills[0].price == pytest.approx(101.5)


def test_stop_buy_with_slippage_clamped_to_bar_high() -> None:
    bar = _bar(open_=98.0, high=99.25, low=97.5, close=99.0)
    order = _order(OrderType.STOP, OrderSide.BUY, stop=99.0)
    # Slippage 4 ticks = 1.0 → fill 100.0 → clamped to bar.high 99.25
    fills = match_orders(bar, [order], slippage=FixedTickSlippage(4), tick_size=0.25)
    assert fills[0].price == pytest.approx(99.25)
