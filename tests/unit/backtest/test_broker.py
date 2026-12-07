"""Tests for `tickforge.backtest.broker.SimulatedBroker`.

Two property tests guard the most critical invariants:

* `test_property_equity_equals_initial_plus_realized_minus_commission_plus_unrealized`
  is the explicit equity-via-two-paths check called out in
  `docs/backtest-semantics.md`. If the broker double-counts realized PnL
  this test fires immediately.

* `test_property_position_netting_invariant` asserts that the position
  qty equals net of all applied fill signed_qtys — the netting contract.
"""

from __future__ import annotations

from datetime import UTC, datetime
from math import isclose

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tickforge.backtest.broker import SimulatedBroker
from tickforge.backtest.commission import PerContract
from tickforge.backtest.types import (
    Fill,
    OrderSide,
    OrderStatus,
    OrderType,
)


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, s, tzinfo=UTC)


def _fill(
    side: OrderSide,
    qty: int,
    price: float,
    *,
    order_id: int = 1,
    commission: float = 0.0,
    time: datetime | None = None,
) -> Fill:
    return Fill(
        order_id=order_id,
        time=time or _t(),
        symbol="ES",
        side=side,
        qty=qty,
        price=price,
        commission=commission,
        slippage=0.0,
    )


def _broker(initial_cash: float = 100_000.0) -> SimulatedBroker:
    return SimulatedBroker(
        symbol="ES",
        point_value=50.0,
        tick_size=0.25,
        initial_cash=initial_cash,
        commission=PerContract(rate=2.0),
    )


# ─── Initial state ──────────────────────────────────────────────────────────


def test_initial_state_is_clean() -> None:
    b = _broker()
    assert b.cash == 100_000.0
    assert b.position.is_flat()
    assert b.pending_orders == []
    assert b.trades == []
    assert b.equity(mark_price=100.0) == 100_000.0


# ─── place_order ────────────────────────────────────────────────────────────


def test_place_market_order_returns_id_and_queues_order() -> None:
    b = _broker()
    order_id = b.place_order(
        time=_t(),
        side=OrderSide.BUY,
        qty=2,
        type_=OrderType.MARKET,
    )
    assert order_id >= 1
    assert len(b.pending_orders) == 1
    o = b.pending_orders[0]
    assert o.id == order_id
    assert o.status is OrderStatus.PENDING


def test_place_order_ids_are_unique_and_increasing() -> None:
    b = _broker()
    a = b.place_order(time=_t(), side=OrderSide.BUY, qty=1, type_=OrderType.MARKET)
    bb = b.place_order(time=_t(1), side=OrderSide.BUY, qty=1, type_=OrderType.MARKET)
    c = b.place_order(time=_t(2), side=OrderSide.BUY, qty=1, type_=OrderType.MARKET)
    assert a < bb < c


# ─── Position math: opening + growing same direction ────────────────────────


def test_open_long_position() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=2, price=100.0))
    assert b.position.qty == 2
    assert b.position.avg_entry_price == 100.0


def test_grow_long_position_averages_entry() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=2, price=100.0))
    b.apply_fill(_fill(OrderSide.BUY, qty=2, price=110.0))
    # Combined avg: (2*100 + 2*110) / 4 = 105
    assert b.position.qty == 4
    assert b.position.avg_entry_price == pytest.approx(105.0)


def test_open_short_position() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=100.0))
    assert b.position.qty == -1
    assert b.position.avg_entry_price == 100.0


# ─── Closing — realized PnL into cash ───────────────────────────────────────


def test_close_long_position_with_profit() -> None:
    b = _broker(initial_cash=100_000.0)
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, commission=2.0))
    # commission = 2 → cash 99_998
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=110.0, commission=2.0, order_id=2))
    # realized = (110-100) * 1 * 50 = 500
    # cash = 99998 + 500 - 2 = 100_496
    assert b.cash == pytest.approx(100_496.0)
    assert b.position.is_flat()
    assert len(b.trades) == 1
    trade = b.trades[0]
    assert trade.gross_pnl == pytest.approx(500.0)
    assert trade.net_pnl == pytest.approx(496.0)


def test_close_short_position_with_profit() -> None:
    b = _broker(initial_cash=100_000.0)
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=100.0, commission=2.0))
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=95.0, commission=2.0, order_id=2))
    # short realized = (100-95) * 1 * 50 = 250
    assert b.cash == pytest.approx(100_000.0 - 2 - 2 + 250.0)
    assert b.position.is_flat()
    assert len(b.trades) == 1
    assert b.trades[0].gross_pnl == pytest.approx(250.0)


def test_close_long_with_loss() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0))
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=95.0, order_id=2))
    # realized = (95-100)*1*50 = -250
    assert b.cash == pytest.approx(100_000.0 - 250.0)
    assert b.trades[0].gross_pnl == pytest.approx(-250.0)


# ─── Partial close — Trade emitted, position shrinks ────────────────────────


def test_partial_close_emits_trade_and_shrinks_position() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=3, price=100.0))
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=110.0, order_id=2))
    # 1 contract realized = (110-100)*1*50 = 500
    assert b.cash == pytest.approx(100_500.0)
    assert b.position.qty == 2
    assert b.position.avg_entry_price == 100.0
    assert len(b.trades) == 1
    assert b.trades[0].qty == 1


# ─── Flip — close then re-open opposite direction ───────────────────────────


def test_flip_position_long_to_short() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=2, price=100.0))
    # Sell 3: closes 2 long, opens 1 short
    b.apply_fill(_fill(OrderSide.SELL, qty=3, price=110.0, order_id=2))
    # realized on closed 2 longs: (110-100)*2*50 = 1000
    assert b.cash == pytest.approx(100_000.0 + 1000.0)
    assert b.position.qty == -1
    assert b.position.avg_entry_price == 110.0  # new short starts at flip price
    assert len(b.trades) == 1


# ─── Equity ────────────────────────────────────────────────────────────────


def test_equity_flat_equals_cash() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0))
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=110.0, order_id=2))
    # Flat — equity equals cash regardless of mark_price
    for mark in (90.0, 100.0, 110.0, 1000.0):
        assert b.equity(mark_price=mark) == b.cash


def test_equity_with_open_long_includes_unrealized() -> None:
    b = _broker()
    b.apply_fill(_fill(OrderSide.BUY, qty=2, price=100.0, commission=4.0))
    # cash 99_996; mark at 105: unrealized = (105-100)*2*50 = 500
    eq = b.equity(mark_price=105.0)
    assert eq == pytest.approx(100_496.0)


def test_equity_does_not_double_count_realized() -> None:
    """The cash counter already includes realized PnL. equity = cash + unrealized
    only — never + sum(realized)."""
    b = _broker(initial_cash=100_000.0)
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0))
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=110.0, order_id=2))  # close
    # cash = 100000 + 500
    # If we erroneously added realized again, equity would be 100000 + 500 + 500 = 101000
    # Correct answer when flat: equity == cash regardless of mark
    assert b.equity(mark_price=120.0) == pytest.approx(100_500.0)


# ─── Cancel ─────────────────────────────────────────────────────────────────


def test_cancel_pending_order_marks_it_cancelled() -> None:
    b = _broker()
    oid = b.place_order(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        type_=OrderType.LIMIT,
        limit_price=99.0,
    )
    b.cancel(oid)
    # CANCELLED is NOT in pending_orders (matcher won't see it).
    assert b.pending_orders == []
    o = next(o for o in b.all_orders() if o.id == oid)
    assert o.status is OrderStatus.CANCELLED


def test_cancel_unknown_order_id_raises() -> None:
    b = _broker()
    with pytest.raises(KeyError):
        b.cancel(999)


# ─── Bracket orders ─────────────────────────────────────────────────────────


def test_submit_bracket_only_entry_is_pending() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    pending_ids = [o.id for o in b.pending_orders if o.status is OrderStatus.PENDING]
    assert pending_ids == [parent_id]


def test_bracket_children_activate_on_entry_fill() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    active = [o for o in b.pending_orders if o.status is OrderStatus.PENDING]
    # entry no longer pending; SL and TP now pending
    assert len(active) == 2
    types = {o.type for o in active}
    assert types == {OrderType.STOP, OrderType.LIMIT}
    sides = {o.side for o in active}
    assert sides == {OrderSide.SELL}  # both exit-sells for a long


def test_bracket_one_cancels_other_on_fill() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    active = [o for o in b.pending_orders if o.status is OrderStatus.PENDING]
    tp = next(o for o in active if o.type is OrderType.LIMIT)
    sl = next(o for o in active if o.type is OrderType.STOP)

    # TP fills first → SL must be auto-cancelled
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=105.0, order_id=tp.id))
    sl_after = next(o for o in b.all_orders() if o.id == sl.id)
    assert sl_after.status is OrderStatus.CANCELLED


def test_bracket_unfilled_limit_entry_never_activates_children() -> None:
    """A limit entry that never fills leaves SL/TP forever inactive."""
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.LIMIT,
        entry_price=95.0,
        stop_price=90.0,
        target_price=100.0,
    )
    # No fill happened. The broker still holds the children inactive.
    # SL and TP must NOT appear in pending_orders' PENDING set.
    pending_active = [o for o in b.pending_orders if o.status is OrderStatus.PENDING]
    assert [o.id for o in pending_active] == [parent_id]
    # Cancel the parent → children too, even though they were inactive.
    b.cancel(parent_id)
    all_orders = b.all_orders()
    children = [o for o in all_orders if o.parent_id == parent_id]
    assert len(children) == 2
    assert all(o.status is OrderStatus.CANCELLED for o in children)


def test_cancel_parent_after_fill_cancels_active_children() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    b.cancel(parent_id)
    # Both children should be cancelled too
    children = [o for o in b.all_orders() if o.parent_id == parent_id]
    assert all(c.status is OrderStatus.CANCELLED for c in children)


# ─── Bracket modify (Phase 5c Part 2) ──────────────────────────────────────


def test_modify_bracket_child_updates_sl_and_refreshes_time() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))

    sl = next(o for o in b.pending_orders if o.type is OrderType.STOP)
    assert sl.stop_price == 95.0
    old_time = sl.time

    child_id, kind, old_price, new_price = b.modify_bracket_child(
        parent_id, time=_t(30), new_stop=96.5
    )
    assert child_id == sl.id
    assert kind == "sl"
    assert old_price == 95.0
    assert new_price == 96.5

    sl_after = next(o for o in b.all_orders() if o.id == sl.id)
    assert sl_after.stop_price == 96.5
    assert sl_after.limit_price is None  # unchanged
    assert sl_after.time == _t(30)
    assert sl_after.time != old_time
    assert sl_after.status is OrderStatus.PENDING  # still active


def test_modify_bracket_child_updates_tp() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    tp = next(o for o in b.pending_orders if o.type is OrderType.LIMIT)

    child_id, kind, old_price, new_price = b.modify_bracket_child(
        parent_id, time=_t(10), new_limit=110.0
    )
    assert child_id == tp.id
    assert kind == "tp"
    assert old_price == 105.0
    assert new_price == 110.0

    tp_after = next(o for o in b.all_orders() if o.id == tp.id)
    assert tp_after.limit_price == 110.0
    assert tp_after.stop_price is None  # SL not touched


def test_modify_bracket_child_works_while_children_still_inactive() -> None:
    """Strategy may adjust SL/TP between submit_bracket and entry fill."""
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.LIMIT,
        entry_price=99.0,
        stop_price=95.0,
        target_price=105.0,
    )
    # SL is INACTIVE until the parent limit fills.
    sl_before = next(
        o for o in b.all_orders() if o.parent_id == parent_id and o.type is OrderType.STOP
    )
    assert sl_before.status is OrderStatus.INACTIVE

    _, kind, old_price, new_price = b.modify_bracket_child(parent_id, time=_t(5), new_stop=94.0)
    assert kind == "sl"
    assert old_price == 95.0
    assert new_price == 94.0
    sl_after = next(o for o in b.all_orders() if o.id == sl_before.id)
    assert sl_after.stop_price == 94.0
    # Status preserved — still waiting for the parent.
    assert sl_after.status is OrderStatus.INACTIVE


def test_modify_bracket_child_rejects_when_neither_or_both_prices_set() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    with pytest.raises(ValueError, match="exactly one"):
        b.modify_bracket_child(parent_id, time=_t(1))
    with pytest.raises(ValueError, match="exactly one"):
        b.modify_bracket_child(parent_id, time=_t(1), new_stop=94.0, new_limit=110.0)


def test_modify_bracket_child_rejects_unknown_parent() -> None:
    b = _broker()
    with pytest.raises(KeyError, match="unknown parent order id 999"):
        b.modify_bracket_child(999, time=_t(1), new_stop=94.0)


def test_modify_bracket_child_rejects_non_bracket_parent() -> None:
    b = _broker()
    # Plain (non-bracket) order has no children to modify.
    order_id = b.place_order(time=_t(), side=OrderSide.BUY, qty=1, type_=OrderType.MARKET)
    with pytest.raises(ValueError, match="no SL child"):
        b.modify_bracket_child(order_id, time=_t(1), new_stop=94.0)
    with pytest.raises(ValueError, match="no TP child"):
        b.modify_bracket_child(order_id, time=_t(1), new_limit=110.0)


def test_modify_bracket_child_rejects_filled_child() -> None:
    """Once SL fills (TP cancelled by OCO), modify_sl must raise.

    This is the conservative-conflict-resolution rule: if matching in the
    current 1s bar already triggered the old SL, the child is FILLED before
    the on_bar_update callback runs, and a modify attempt is an error
    (the original Trailing-SL decision is moot).
    """
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    sl = next(o for o in b.pending_orders if o.type is OrderType.STOP)
    # SL fills → exit.
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=95.0, order_id=sl.id))
    with pytest.raises(ValueError, match="filled"):
        b.modify_bracket_child(parent_id, time=_t(10), new_stop=96.0)


def test_modify_bracket_child_rejects_cancelled_child() -> None:
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    tp = next(o for o in b.pending_orders if o.type is OrderType.LIMIT)
    # TP fills → SL cancelled by OCO.
    b.apply_fill(_fill(OrderSide.SELL, qty=1, price=105.0, order_id=tp.id))
    with pytest.raises(ValueError, match="cancelled"):
        b.modify_bracket_child(parent_id, time=_t(10), new_stop=96.0)


def test_modify_bracket_child_repeated_modify_chains() -> None:
    """Trailing SL: each modify replaces the previous value."""
    b = _broker()
    parent_id = b.submit_bracket(
        time=_t(),
        side=OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    b.apply_fill(_fill(OrderSide.BUY, qty=1, price=100.0, order_id=parent_id))
    _, _, old1, new1 = b.modify_bracket_child(parent_id, time=_t(10), new_stop=96.0)
    _, _, old2, new2 = b.modify_bracket_child(parent_id, time=_t(20), new_stop=97.5)
    assert (old1, new1) == (95.0, 96.0)
    assert (old2, new2) == (96.0, 97.5)
    sl = next(o for o in b.pending_orders if o.type is OrderType.STOP)
    assert sl.stop_price == 97.5


# ─── Hypothesis property tests ──────────────────────────────────────────────


@st.composite
def _random_fill_sequence(draw: st.DrawFn) -> list[tuple[OrderSide, int, float]]:
    n = draw(st.integers(min_value=1, max_value=12))
    seq: list[tuple[OrderSide, int, float]] = []
    for _ in range(n):
        side = draw(st.sampled_from([OrderSide.BUY, OrderSide.SELL]))
        qty = draw(st.integers(min_value=1, max_value=5))
        price = draw(st.floats(min_value=50.0, max_value=200.0, allow_nan=False))
        seq.append((side, qty, price))
    return seq


@given(_random_fill_sequence())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=120)
def test_property_position_netting_invariant(
    seq: list[tuple[OrderSide, int, float]],
) -> None:
    """Position.qty must equal sum of signed_qtys across all applied fills."""
    b = _broker(initial_cash=1_000_000.0)
    expected_net = 0
    for i, (side, qty, price) in enumerate(seq, start=1):
        b.apply_fill(_fill(side, qty, price, order_id=i, time=_t(i)))
        expected_net += qty * side.sign
    assert b.position.qty == expected_net


@given(
    seq=_random_fill_sequence(),
    mark=st.floats(min_value=50.0, max_value=200.0, allow_nan=False),
)
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=100)
def test_property_equity_equals_initial_plus_realized_minus_commission_plus_unrealized(
    seq: list[tuple[OrderSide, int, float]],
    mark: float,
) -> None:
    """The two-paths equity check — the canonical defense against the
    double-counting bug.

    Way A (cash counter):
        equity_A = broker.cash + unrealized(mark)

    Way B (formula):
        equity_B = initial_cash + Σ(trade.realized_pnl)
                                - Σ(fill.commission so far)
                                + unrealized(mark)

    These must be identical at every moment in the run.
    """
    initial = 1_000_000.0
    b = _broker(initial_cash=initial)
    total_commission_paid = 0.0
    for i, (side, qty, price) in enumerate(seq, start=1):
        commission = b.commission_model.charge(side, qty, price, b.point_value)
        b.apply_fill(_fill(side, qty, price, order_id=i, time=_t(i), commission=commission))
        total_commission_paid += commission

    equity_a = b.equity(mark_price=mark)
    total_realized = sum(t.gross_pnl for t in b.trades)
    unrealized = b.position.unrealized_pnl(mark, b.point_value)
    equity_b = initial + total_realized - total_commission_paid + unrealized

    assert isclose(equity_a, equity_b, rel_tol=1e-9, abs_tol=1e-6), (
        f"equity_a={equity_a}, equity_b={equity_b}, diff={equity_a - equity_b}"
    )


@given(
    seq=_random_fill_sequence(),
)
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=80)
def test_property_cash_drift_equals_realized_minus_commission(
    seq: list[tuple[OrderSide, int, float]],
) -> None:
    """Cash drift from initial must equal sum(realized) - sum(commission)."""
    initial = 1_000_000.0
    b = _broker(initial_cash=initial)
    total_commission = 0.0
    for i, (side, qty, price) in enumerate(seq, start=1):
        commission = b.commission_model.charge(side, qty, price, b.point_value)
        b.apply_fill(_fill(side, qty, price, order_id=i, time=_t(i), commission=commission))
        total_commission += commission

    total_realized = sum(t.gross_pnl for t in b.trades)
    expected_cash = initial + total_realized - total_commission
    assert isclose(b.cash, expected_cash, rel_tol=1e-9, abs_tol=1e-6)
