"""Tests for the `_extract_sl_tp_history` helper in `main_window.py`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tradeview.backtest.event_log import EventLog
from tradeview.backtest.types import Fill, OrderSide, Trade
from tradeview.gui.main_window import _extract_sl_tp_history


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _trade(parent_id: int = 1) -> Trade:
    return Trade(
        entry=Fill(
            order_id=parent_id,
            time=_t(0),
            symbol="ES",
            side=OrderSide.BUY,
            qty=1,
            price=100.0,
            commission=0.0,
            slippage=0.0,
        ),
        exit=Fill(
            order_id=99,
            time=_t(60),
            symbol="ES",
            side=OrderSide.SELL,
            qty=1,
            price=105.0,
            commission=0.0,
            slippage=0.0,
        ),
        qty=1,
        point_value=50.0,
    )


def test_empty_event_log_returns_empty_histories() -> None:
    log = EventLog()
    sl, tp = _extract_sl_tp_history(log, _trade())
    assert sl == []
    assert tp == []


def test_sl_modifies_emit_seeded_history() -> None:
    """The first modify event's `old` field seeds the initial value at
    `trade.entry.time` so the chart pane has something to draw at t=0."""
    log = EventLog()
    log.order_sl_tp_updated(
        _t(30),
        {"parent_id": 1, "child_id": 2, "kind": "sl", "old": 95.0, "new": 96.5},
    )
    log.order_sl_tp_updated(
        _t(45),
        {"parent_id": 1, "child_id": 2, "kind": "sl", "old": 96.5, "new": 97.0},
    )
    sl, tp = _extract_sl_tp_history(log, _trade())
    assert sl == [(_t(0), 95.0), (_t(30), 96.5), (_t(45), 97.0)]
    assert tp == []


def test_tp_modifies_emit_seeded_history() -> None:
    log = EventLog()
    log.order_sl_tp_updated(
        _t(30),
        {"parent_id": 1, "child_id": 3, "kind": "tp", "old": 110.0, "new": 108.0},
    )
    sl, tp = _extract_sl_tp_history(log, _trade())
    assert sl == []
    assert tp == [(_t(0), 110.0), (_t(30), 108.0)]


def test_events_for_other_parent_ids_are_ignored() -> None:
    log = EventLog()
    log.order_sl_tp_updated(
        _t(30),
        {"parent_id": 999, "child_id": 2, "kind": "sl", "old": 95.0, "new": 96.0},
    )
    sl, tp = _extract_sl_tp_history(log, _trade(parent_id=1))
    assert sl == []
    assert tp == []


def test_non_modify_events_are_ignored() -> None:
    log = EventLog()
    log.bar_close(_t(0), {"symbol": "ES", "timeframe": "1m"})
    log.order_filled(_t(10), {"order_id": 1, "price": 100.0})
    sl, tp = _extract_sl_tp_history(log, _trade())
    assert sl == []
    assert tp == []


def test_mixed_sl_and_tp_modifies_split_correctly() -> None:
    log = EventLog()
    log.order_sl_tp_updated(
        _t(20),
        {"parent_id": 1, "child_id": 2, "kind": "sl", "old": 95.0, "new": 96.0},
    )
    log.order_sl_tp_updated(
        _t(40),
        {"parent_id": 1, "child_id": 3, "kind": "tp", "old": 110.0, "new": 108.0},
    )
    log.order_sl_tp_updated(
        _t(50),
        {"parent_id": 1, "child_id": 2, "kind": "sl", "old": 96.0, "new": 97.0},
    )
    sl, tp = _extract_sl_tp_history(log, _trade())
    assert sl == [(_t(0), 95.0), (_t(20), 96.0), (_t(50), 97.0)]
    assert tp == [(_t(0), 110.0), (_t(40), 108.0)]
