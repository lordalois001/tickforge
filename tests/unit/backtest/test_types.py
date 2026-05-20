"""Tests for `tradeview.backtest.types`."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tradeview.backtest.types import (
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    Trade,
)

# ─── Enums ───────────────────────────────────────────────────────────────────


def test_order_type_values_cover_phase_2_scope() -> None:
    assert {ot.value for ot in OrderType} == {"market", "limit", "stop", "stop_limit"}


def test_order_side_buy_and_sell() -> None:
    assert {os.value for os in OrderSide} == {"buy", "sell"}
    assert OrderSide.BUY.sign == 1
    assert OrderSide.SELL.sign == -1


def test_order_status_lifecycle_values() -> None:
    assert {s.value for s in OrderStatus} == {
        "pending",
        "inactive",
        "filled",
        "cancelled",
        "rejected",
    }


# ─── Order ──────────────────────────────────────────────────────────────────


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, s, tzinfo=UTC)


def test_order_market_basic_fields() -> None:
    o = Order(
        id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=2,
        type=OrderType.MARKET,
    )
    assert o.status is OrderStatus.PENDING
    assert o.limit_price is None
    assert o.stop_price is None
    assert o.parent_id is None
    assert o.linked_oco_id is None


def test_order_is_frozen_and_slotted() -> None:
    o = Order(id=1, time=_t(), symbol="ES", side=OrderSide.BUY, qty=1, type=OrderType.MARKET)
    with pytest.raises(dataclasses.FrozenInstanceError):
        o.qty = 5  # type: ignore[misc]
    assert not hasattr(o, "__dict__")


def test_order_limit_requires_limit_price_via_post_init() -> None:
    with pytest.raises(ValueError, match="limit_price required"):
        Order(id=1, time=_t(), symbol="ES", side=OrderSide.BUY, qty=1, type=OrderType.LIMIT)


def test_order_stop_requires_stop_price() -> None:
    with pytest.raises(ValueError, match="stop_price required"):
        Order(id=1, time=_t(), symbol="ES", side=OrderSide.BUY, qty=1, type=OrderType.STOP)


def test_order_stop_limit_requires_both_prices() -> None:
    with pytest.raises(ValueError, match="stop_limit"):
        Order(
            id=1,
            time=_t(),
            symbol="ES",
            side=OrderSide.BUY,
            qty=1,
            type=OrderType.STOP_LIMIT,
            stop_price=100.0,
            # missing limit_price
        )


def test_order_qty_must_be_positive() -> None:
    with pytest.raises(ValueError, match="qty must be > 0"):
        Order(id=1, time=_t(), symbol="ES", side=OrderSide.BUY, qty=0, type=OrderType.MARKET)
    with pytest.raises(ValueError, match="qty must be > 0"):
        Order(id=1, time=_t(), symbol="ES", side=OrderSide.BUY, qty=-1, type=OrderType.MARKET)


# ─── Fill ───────────────────────────────────────────────────────────────────


def test_fill_basic_fields() -> None:
    f = Fill(
        order_id=42,
        time=_t(1),
        symbol="ES",
        side=OrderSide.BUY,
        qty=2,
        price=100.25,
        commission=2.0,
        slippage=0.5,
    )
    assert f.side_sign == 1
    assert f.signed_qty == 2


def test_fill_signed_qty_for_sell() -> None:
    f = Fill(
        order_id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.SELL,
        qty=3,
        price=100.0,
        commission=0.0,
        slippage=0.0,
    )
    assert f.signed_qty == -3
    assert f.side_sign == -1


def test_fill_is_frozen() -> None:
    f = Fill(
        order_id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        price=100.0,
        commission=0.0,
        slippage=0.0,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.price = 99.0  # type: ignore[misc]


# ─── Position ───────────────────────────────────────────────────────────────


def test_flat_position_is_zero() -> None:
    p = Position(symbol="ES")
    assert p.qty == 0
    assert p.is_flat()
    assert not p.is_long()
    assert not p.is_short()
    assert p.unrealized_pnl(current_price=100.0, point_value=50.0) == 0.0


def test_long_position_pnl() -> None:
    p = Position(symbol="ES", qty=2, avg_entry_price=100.0)
    # +2 contracts, mark 102, point_value 50 → (102-100)*2*50 = 200
    assert p.unrealized_pnl(current_price=102.0, point_value=50.0) == pytest.approx(200.0)
    assert p.is_long()


def test_short_position_pnl() -> None:
    p = Position(symbol="ES", qty=-1, avg_entry_price=100.0)
    # -1 contract, mark 98, point_value 50 → (98-100)*-1*50 = 100
    assert p.unrealized_pnl(current_price=98.0, point_value=50.0) == pytest.approx(100.0)
    assert p.is_short()


def test_position_is_frozen() -> None:
    p = Position(symbol="ES", qty=1, avg_entry_price=100.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.qty = 2  # type: ignore[misc]


# ─── Trade (closed round trip) ──────────────────────────────────────────────


def test_trade_long_winning() -> None:
    entry = Fill(
        order_id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=2,
        price=100.0,
        commission=1.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(10),
        symbol="ES",
        side=OrderSide.SELL,
        qty=2,
        price=105.0,
        commission=1.0,
        slippage=0.0,
    )
    t = Trade(entry=entry, exit=exit_, qty=2, point_value=50.0)
    # gross pnl = (105-100) * 2 * 50 = 500; net = 500 - 1 - 1 = 498
    assert t.gross_pnl == pytest.approx(500.0)
    assert t.net_pnl == pytest.approx(498.0)
    assert t.is_winner
    assert t.duration_seconds == 10
    assert t.side is OrderSide.BUY


def test_trade_short_winning() -> None:
    entry = Fill(
        order_id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.SELL,
        qty=1,
        price=100.0,
        commission=1.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(10),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        price=95.0,
        commission=1.0,
        slippage=0.0,
    )
    t = Trade(entry=entry, exit=exit_, qty=1, point_value=50.0)
    # short: gross pnl = (100-95) * 1 * 50 = 250 — gain when buying back lower
    assert t.gross_pnl == pytest.approx(250.0)
    assert t.net_pnl == pytest.approx(248.0)
    assert t.is_winner
    assert t.side is OrderSide.SELL


def test_trade_loser_marked_correctly() -> None:
    entry = Fill(
        order_id=1,
        time=_t(),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        price=100.0,
        commission=0.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(10),
        symbol="ES",
        side=OrderSide.SELL,
        qty=1,
        price=99.0,
        commission=0.0,
        slippage=0.0,
    )
    t = Trade(entry=entry, exit=exit_, qty=1, point_value=50.0)
    assert t.gross_pnl == pytest.approx(-50.0)
    assert not t.is_winner


# ─── Hypothesis: Position arithmetic ────────────────────────────────────────


@given(
    qty=st.integers(min_value=-100, max_value=100).filter(lambda q: q != 0),
    entry=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    mark=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    pv=st.floats(min_value=0.01, max_value=1e3, allow_nan=False, allow_infinity=False),
)
def test_property_long_short_pnl_sign_consistent(
    qty: int,
    entry: float,
    mark: float,
    pv: float,
) -> None:
    """Long positions gain when mark > entry, short positions gain when mark < entry."""
    p = Position(symbol="X", qty=qty, avg_entry_price=entry)
    pnl = p.unrealized_pnl(current_price=mark, point_value=pv)
    if mark == entry:
        assert pnl == pytest.approx(0.0)
    elif (qty > 0 and mark > entry) or (qty < 0 and mark < entry):
        assert pnl > 0
    else:
        assert pnl < 0


@given(
    qty=st.integers(min_value=1, max_value=100),
    entry_price=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    exit_price=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    pv=st.floats(min_value=0.01, max_value=1e3, allow_nan=False, allow_infinity=False),
)
def test_property_long_trade_pnl_matches_price_diff(
    qty: int,
    entry_price: float,
    exit_price: float,
    pv: float,
) -> None:
    entry = Fill(
        order_id=1,
        time=_t(),
        symbol="X",
        side=OrderSide.BUY,
        qty=qty,
        price=entry_price,
        commission=0.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(10),
        symbol="X",
        side=OrderSide.SELL,
        qty=qty,
        price=exit_price,
        commission=0.0,
        slippage=0.0,
    )
    t = Trade(entry=entry, exit=exit_, qty=qty, point_value=pv)
    expected = (exit_price - entry_price) * qty * pv
    assert t.gross_pnl == pytest.approx(expected)


@given(
    qty=st.integers(min_value=1, max_value=100),
    entry_price=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    exit_price=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    pv=st.floats(min_value=0.01, max_value=1e3, allow_nan=False, allow_infinity=False),
)
def test_property_short_trade_pnl_inverts_price_diff(
    qty: int,
    entry_price: float,
    exit_price: float,
    pv: float,
) -> None:
    entry = Fill(
        order_id=1,
        time=_t(),
        symbol="X",
        side=OrderSide.SELL,
        qty=qty,
        price=entry_price,
        commission=0.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(10),
        symbol="X",
        side=OrderSide.BUY,
        qty=qty,
        price=exit_price,
        commission=0.0,
        slippage=0.0,
    )
    t = Trade(entry=entry, exit=exit_, qty=qty, point_value=pv)
    # Short: gain = entry - exit
    expected = (entry_price - exit_price) * qty * pv
    assert t.gross_pnl == pytest.approx(expected)
