"""Tests for `tradeview.backtest.slippage`."""

from __future__ import annotations

import pytest

from tradeview.backtest.slippage import (
    FixedTickSlippage,
    SlippageModel,
    VolumeProportionalSlippage,
)
from tradeview.backtest.types import OrderSide

# ─── FixedTickSlippage ──────────────────────────────────────────────────────


def test_fixed_tick_slippage_pushes_buy_higher() -> None:
    s = FixedTickSlippage(ticks=2)
    # tick_size 0.25 → 2 ticks = 0.5 against buyer
    p = s.apply(reference_price=100.0, side=OrderSide.BUY, tick_size=0.25, bar_volume=None)
    assert p == pytest.approx(100.5)


def test_fixed_tick_slippage_pushes_sell_lower() -> None:
    s = FixedTickSlippage(ticks=2)
    p = s.apply(reference_price=100.0, side=OrderSide.SELL, tick_size=0.25, bar_volume=None)
    assert p == pytest.approx(99.5)


def test_fixed_tick_slippage_zero_ticks_is_passthrough() -> None:
    s = FixedTickSlippage(ticks=0)
    assert s.apply(100.0, OrderSide.BUY, 0.25, None) == 100.0
    assert s.apply(100.0, OrderSide.SELL, 0.25, None) == 100.0


def test_fixed_tick_slippage_satisfies_protocol() -> None:
    s: SlippageModel = FixedTickSlippage(ticks=1)
    assert isinstance(s, SlippageModel)


def test_fixed_tick_slippage_negative_ticks_rejected() -> None:
    with pytest.raises(ValueError, match="ticks must be >= 0"):
        FixedTickSlippage(ticks=-1)


# ─── VolumeProportionalSlippage ─────────────────────────────────────────────


def test_volume_proportional_falls_back_to_fixed_when_volume_none() -> None:
    """Dukascopy case: bar volume is None → use the base_ticks as fixed."""
    s = VolumeProportionalSlippage(base_ticks=2, scale_per_unit=0.0001)
    p = s.apply(100.0, OrderSide.BUY, tick_size=0.25, bar_volume=None)
    # Same as FixedTickSlippage(2): +0.5
    assert p == pytest.approx(100.5)


def test_volume_proportional_scales_with_volume() -> None:
    """Larger bar volume → more slippage."""
    s = VolumeProportionalSlippage(base_ticks=1, scale_per_unit=0.01)
    # base 1 tick, plus 0.01 per unit of volume. At volume=100, +1 tick more.
    p = s.apply(100.0, OrderSide.BUY, tick_size=0.25, bar_volume=100.0)
    # total slippage = (1 + 0.01 * 100) ticks = 2 ticks = 0.5
    assert p == pytest.approx(100.5)


def test_volume_proportional_zero_volume_uses_base() -> None:
    s = VolumeProportionalSlippage(base_ticks=2, scale_per_unit=0.5)
    p = s.apply(100.0, OrderSide.BUY, tick_size=0.25, bar_volume=0.0)
    assert p == pytest.approx(100.5)  # only base


def test_volume_proportional_sell_direction() -> None:
    s = VolumeProportionalSlippage(base_ticks=1, scale_per_unit=0.0)
    p = s.apply(100.0, OrderSide.SELL, tick_size=0.25, bar_volume=999.0)
    assert p == pytest.approx(99.75)


def test_volume_proportional_negative_params_rejected() -> None:
    with pytest.raises(ValueError):
        VolumeProportionalSlippage(base_ticks=-1, scale_per_unit=0.1)
    with pytest.raises(ValueError):
        VolumeProportionalSlippage(base_ticks=1, scale_per_unit=-0.1)


# ─── direction invariant ────────────────────────────────────────────────────


def test_slippage_never_helps_the_trader_buy() -> None:
    for s in (
        FixedTickSlippage(ticks=1),
        VolumeProportionalSlippage(base_ticks=1, scale_per_unit=0.001),
    ):
        ref = 100.0
        p = s.apply(ref, OrderSide.BUY, 0.25, bar_volume=10.0)
        assert p >= ref


def test_slippage_never_helps_the_trader_sell() -> None:
    for s in (
        FixedTickSlippage(ticks=1),
        VolumeProportionalSlippage(base_ticks=1, scale_per_unit=0.001),
    ):
        ref = 100.0
        p = s.apply(ref, OrderSide.SELL, 0.25, bar_volume=10.0)
        assert p <= ref
