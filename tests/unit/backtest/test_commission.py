"""Tests for `tickforge.backtest.commission`."""

from __future__ import annotations

import pytest

from tickforge.backtest.commission import (
    CommissionModel,
    PercentOfNotional,
    PerContract,
    PerTrade,
)
from tickforge.backtest.types import OrderSide

# ─── PerContract ────────────────────────────────────────────────────────────


def test_per_contract_charges_rate_times_qty() -> None:
    c = PerContract(rate=2.5)
    f = c.charge(side=OrderSide.BUY, qty=3, fill_price=100.0, point_value=50.0)
    assert f == pytest.approx(7.5)


def test_per_contract_doesnt_depend_on_price_or_side() -> None:
    c = PerContract(rate=1.0)
    for side in (OrderSide.BUY, OrderSide.SELL):
        for price in (10.0, 1_000_000.0):
            assert c.charge(side, qty=5, fill_price=price, point_value=50.0) == 5.0


def test_per_contract_negative_rate_rejected() -> None:
    with pytest.raises(ValueError):
        PerContract(rate=-1.0)


# ─── PerTrade ───────────────────────────────────────────────────────────────


def test_per_trade_flat_regardless_of_qty() -> None:
    c = PerTrade(rate=5.0)
    for q in (1, 10, 100):
        assert c.charge(OrderSide.BUY, qty=q, fill_price=100.0, point_value=50.0) == 5.0


def test_per_trade_negative_rate_rejected() -> None:
    with pytest.raises(ValueError):
        PerTrade(rate=-0.01)


# ─── PercentOfNotional ──────────────────────────────────────────────────────


def test_percent_of_notional_basic() -> None:
    # 0.1% of (price * qty * point_value)
    c = PercentOfNotional(rate=0.001)
    f = c.charge(OrderSide.BUY, qty=2, fill_price=100.0, point_value=50.0)
    # notional = 100 * 2 * 50 = 10000; 0.1% = 10
    assert f == pytest.approx(10.0)


def test_percent_of_notional_scales_with_price() -> None:
    c = PercentOfNotional(rate=0.01)
    low = c.charge(OrderSide.BUY, qty=1, fill_price=100.0, point_value=1.0)
    high = c.charge(OrderSide.BUY, qty=1, fill_price=200.0, point_value=1.0)
    assert high == 2 * low


def test_percent_of_notional_negative_rate_rejected() -> None:
    with pytest.raises(ValueError):
        PercentOfNotional(rate=-0.0001)


# ─── Protocol conformance ──────────────────────────────────────────────────


def test_all_models_satisfy_commission_protocol() -> None:
    models: list[CommissionModel] = [
        PerContract(rate=1.0),
        PerTrade(rate=1.0),
        PercentOfNotional(rate=0.001),
    ]
    for m in models:
        assert isinstance(m, CommissionModel)


# ─── invariants ────────────────────────────────────────────────────────────


def test_commission_is_always_non_negative() -> None:
    for c in (
        PerContract(rate=1.0),
        PerTrade(rate=1.0),
        PercentOfNotional(rate=0.001),
    ):
        for side in (OrderSide.BUY, OrderSide.SELL):
            assert c.charge(side, qty=1, fill_price=100.0, point_value=50.0) >= 0
