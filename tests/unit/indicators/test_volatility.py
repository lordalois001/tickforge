"""Tests for Bollinger Bands and ATR."""

from __future__ import annotations

from math import isclose

import pytest

from tests.unit.indicators.conftest import make_bars
from tradeview.data.types import Timeframe
from tradeview.indicators.base import assert_batch_equals_incremental
from tradeview.indicators.volatility import ATR, BollingerBands

# ─── Bollinger Bands ───────────────────────────────────────────────────────


def test_bb_rejects_invalid_constructor_args() -> None:
    with pytest.raises(ValueError):
        BollingerBands(timeframe=Timeframe.M1, period=1)
    with pytest.raises(ValueError):
        BollingerBands(timeframe=Timeframe.M1, period=20, k=0)


def test_bb_middle_equals_sma_of_window() -> None:
    bb = BollingerBands(timeframe=Timeframe.M1, period=3, k=2.0)
    for bar in make_bars([10.0, 20.0, 30.0]):
        bb.update(bar)
    assert bb.value == 20.0  # middle = SMA(10, 20, 30)


def test_bb_upper_lower_above_below_middle() -> None:
    bb = BollingerBands(timeframe=Timeframe.M1, period=3, k=2.0)
    for bar in make_bars([10.0, 20.0, 30.0]):
        bb.update(bar)
    assert bb.upper_at(0) > bb.value  # type: ignore[operator]
    assert bb.lower_at(0) < bb.value  # type: ignore[operator]


def test_bb_zero_variance_collapses_upper_to_middle() -> None:
    bb = BollingerBands(timeframe=Timeframe.M1, period=3, k=2.0)
    for bar in make_bars([10.0, 10.0, 10.0]):
        bb.update(bar)
    assert bb.value == 10.0
    assert bb.upper_at(0) == 10.0  # std = 0
    assert bb.lower_at(0) == 10.0


def test_bb_returns_none_until_window_full() -> None:
    bb = BollingerBands(timeframe=Timeframe.M1, period=5, k=2.0)
    for bar in make_bars([1.0, 2.0]):
        bb.update(bar)
    assert bb.value is None
    assert bb.upper_at(0) is None
    assert bb.lower_at(0) is None


def test_bb_batch_vs_incremental_equivalent_for_middle() -> None:
    bars = make_bars([10.0 + (i % 7) for i in range(30)])
    assert_batch_equals_incremental(lambda: BollingerBands(timeframe=Timeframe.M1, period=10), bars)


# ─── ATR ───────────────────────────────────────────────────────────────────


def test_atr_rejects_zero_period() -> None:
    with pytest.raises(ValueError):
        ATR(timeframe=Timeframe.M1, period=0)


def test_atr_constant_range_equals_that_range() -> None:
    """If high-low is the same every bar AND no gaps, ATR converges to it."""
    bars = make_bars(
        [100.0] * 20,
        highs=[100.5] * 20,
        lows=[99.5] * 20,
    )
    atr = ATR(timeframe=Timeframe.M1, period=14)
    for bar in bars:
        atr.update(bar)
    assert atr.value is not None
    assert isclose(atr.value, 1.0, rel_tol=1e-6)


def test_atr_returns_none_during_warmup() -> None:
    atr = ATR(timeframe=Timeframe.M1, period=14)
    for bar in make_bars([100.0, 101.0]):
        atr.update(bar)
    assert atr.value is None


def test_atr_batch_vs_incremental_equivalent() -> None:
    bars = make_bars(
        [100.0 + i * 0.1 for i in range(40)],
        highs=[100.0 + i * 0.1 + 0.5 for i in range(40)],
        lows=[100.0 + i * 0.1 - 0.5 for i in range(40)],
    )
    assert_batch_equals_incremental(lambda: ATR(timeframe=Timeframe.M1, period=14), bars)
