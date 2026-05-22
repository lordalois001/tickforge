"""Tests for `BacktestContext.modify_sl` / `modify_tp` (Phase 5c Part 2).

These cover the strategy-facing API: ctx.modify_* takes the bracket parent
id (what `submit_bracket` returns), resolves to the right child, refreshes
its `time` to `ctx.now` (so the matcher excludes it from the current 1s
bar — see broker tests for the look-ahead invariant), and emits an
`ORDER_SL_TP_UPDATED` event when an `EventLog` is wired.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tradeview.backtest.broker import SimulatedBroker
from tradeview.backtest.commission import PerContract
from tradeview.backtest.event_log import EventLog, EventType
from tradeview.backtest.types import Fill, OrderSide, OrderType
from tradeview.strategy.context import BacktestContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _ctx_with_log() -> tuple[BacktestContext, EventLog]:
    broker = SimulatedBroker(
        symbol="ES",
        point_value=50.0,
        tick_size=0.25,
        initial_cash=100_000.0,
        commission=PerContract(rate=0.0),
    )
    log = EventLog()
    ctx = BacktestContext(broker=broker, event_log=log)
    return ctx, log


def _fill_entry(broker: SimulatedBroker, parent_id: int, price: float = 100.0) -> None:
    broker.apply_fill(
        Fill(
            order_id=parent_id,
            time=_t(),
            symbol="ES",
            side=OrderSide.BUY,
            qty=1,
            price=price,
            commission=0.0,
            slippage=0.0,
        )
    )


# ─── Happy paths ───────────────────────────────────────────────────────────


def test_modify_sl_updates_child_and_emits_event() -> None:
    ctx, log = _ctx_with_log()
    ctx.set_clock(_t(30))
    parent_id = ctx.submit_bracket(
        OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    _fill_entry(ctx.broker, parent_id)

    child_id = ctx.modify_sl(parent_id, new_sl=96.5)

    sl = next(o for o in ctx.broker.pending_orders if o.type is OrderType.STOP)
    assert sl.id == child_id
    assert sl.stop_price == 96.5
    assert sl.time == _t(30)  # refreshed for look-ahead

    events = list(log.filter_by_type(EventType.ORDER_SL_TP_UPDATED))
    assert len(events) == 1
    assert events[0].time == _t(30)
    assert events[0].data == {
        "parent_id": parent_id,
        "child_id": child_id,
        "kind": "sl",
        "old": 95.0,
        "new": 96.5,
    }


def test_modify_tp_updates_child_and_emits_event() -> None:
    ctx, log = _ctx_with_log()
    ctx.set_clock(_t(10))
    parent_id = ctx.submit_bracket(
        OrderSide.SELL,
        qty=2,
        entry_type=OrderType.MARKET,
        stop_price=110.0,
        target_price=90.0,
    )
    _fill_entry(ctx.broker, parent_id)  # Note: not a real short fill but covers status

    # For a short bracket, OrderSide.SELL entry → exit-side is BUY.
    # We fudge the entry fill with BUY to mirror the broker test pattern;
    # the modify logic doesn't care about side, only about types.
    child_id = ctx.modify_tp(parent_id, new_tp=88.0)

    tp = next(
        o for o in ctx.broker.all_orders() if o.parent_id == parent_id and o.type is OrderType.LIMIT
    )
    assert tp.id == child_id
    assert tp.limit_price == 88.0
    assert tp.time == _t(10)

    events = list(log.filter_by_type(EventType.ORDER_SL_TP_UPDATED))
    assert len(events) == 1
    assert events[0].data["kind"] == "tp"
    assert events[0].data["old"] == 90.0
    assert events[0].data["new"] == 88.0


def test_modify_works_without_event_log_attached() -> None:
    """Unit-test fixtures may construct BacktestContext without an EventLog;
    modify_* must still work, just without the event side effect."""
    broker = SimulatedBroker(
        symbol="ES",
        point_value=50.0,
        tick_size=0.25,
        commission=PerContract(0.0),
    )
    ctx = BacktestContext(broker=broker)  # no event_log
    ctx.set_clock(_t(5))
    parent_id = ctx.submit_bracket(
        OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    _fill_entry(broker, parent_id)
    ctx.modify_sl(parent_id, new_sl=97.0)
    sl = next(o for o in broker.pending_orders if o.type is OrderType.STOP)
    assert sl.stop_price == 97.0


def test_repeated_modify_chains_old_and_new_values() -> None:
    """Trailing-SL pattern: successive modifies must emit events whose `old`
    fields reflect the previous value, not the original."""
    ctx, log = _ctx_with_log()
    parent_id = ctx.submit_bracket(
        OrderSide.BUY,
        qty=1,
        entry_type=OrderType.MARKET,
        stop_price=95.0,
        target_price=105.0,
    )
    _fill_entry(ctx.broker, parent_id)

    ctx.set_clock(_t(10))
    ctx.modify_sl(parent_id, new_sl=96.0)
    ctx.set_clock(_t(20))
    ctx.modify_sl(parent_id, new_sl=97.5)

    events = list(log.filter_by_type(EventType.ORDER_SL_TP_UPDATED))
    assert len(events) == 2
    assert (events[0].data["old"], events[0].data["new"]) == (95.0, 96.0)
    assert (events[1].data["old"], events[1].data["new"]) == (96.0, 97.5)


# ─── Error paths ───────────────────────────────────────────────────────────


def test_modify_sl_unknown_parent_raises() -> None:
    ctx, _ = _ctx_with_log()
    with pytest.raises(KeyError):
        ctx.modify_sl(999, new_sl=94.0)


def test_modify_sl_on_plain_order_raises() -> None:
    ctx, _ = _ctx_with_log()
    order_id = ctx.buy(qty=1)
    with pytest.raises(ValueError, match="no SL child"):
        ctx.modify_sl(order_id, new_sl=94.0)


def test_modify_tp_on_plain_order_raises() -> None:
    ctx, _ = _ctx_with_log()
    order_id = ctx.buy(qty=1)
    with pytest.raises(ValueError, match="no TP child"):
        ctx.modify_tp(order_id, new_tp=110.0)
