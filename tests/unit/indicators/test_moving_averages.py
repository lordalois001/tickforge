"""Tests for SMA / EMA / WMA — hand-calculated references + properties +
the batch-vs-incremental equivalence."""

from __future__ import annotations

from math import isclose

import pytest

from tests.unit.indicators.conftest import make_bars
from tradeview.data.types import Timeframe
from tradeview.indicators.base import assert_batch_equals_incremental
from tradeview.indicators.moving_averages import EMA, SMA, WMA

# ─── SMA ────────────────────────────────────────────────────────────────────


def test_sma_constructor_rejects_zero_or_negative_period() -> None:
    with pytest.raises(ValueError):
        SMA(timeframe=Timeframe.M1, period=0)
    with pytest.raises(ValueError):
        SMA(timeframe=Timeframe.M1, period=-3)


def test_sma_period_1_equals_close_prices() -> None:
    sma = SMA(timeframe=Timeframe.M1, period=1)
    for bar in make_bars([10.0, 20.0, 30.0]):
        sma.update(bar)
    assert sma.value_at(0) == 30.0
    assert sma.value_at(1) == 20.0
    assert sma.value_at(2) == 10.0


def test_sma_returns_none_until_enough_history() -> None:
    sma = SMA(timeframe=Timeframe.M1, period=3)
    bars = make_bars([10.0, 20.0, 30.0, 40.0])
    sma.update(bars[0])
    assert sma.value is None
    sma.update(bars[1])
    assert sma.value is None
    sma.update(bars[2])
    assert sma.value == 20.0  # (10 + 20 + 30) / 3
    sma.update(bars[3])
    assert sma.value == 30.0  # (20 + 30 + 40) / 3


def test_sma_value_at_negative_n_raises() -> None:
    sma = SMA(timeframe=Timeframe.M1, period=2)
    with pytest.raises(ValueError):
        sma.value_at(-1)


def test_sma_batch_vs_incremental_equivalent() -> None:
    bars = make_bars([float(i) for i in range(20)])
    assert_batch_equals_incremental(lambda: SMA(timeframe=Timeframe.M1, period=5), bars)


# ─── EMA ────────────────────────────────────────────────────────────────────


def test_ema_constructor_rejects_zero_period() -> None:
    with pytest.raises(ValueError):
        EMA(timeframe=Timeframe.M1, period=0)


def test_ema_seed_equals_sma_of_first_period_closes() -> None:
    """First non-None EMA equals the SMA seed."""
    ema = EMA(timeframe=Timeframe.M1, period=3)
    for bar in make_bars([10.0, 20.0, 30.0]):
        ema.update(bar)
    assert ema.value == 20.0  # SMA(10, 20, 30) = 20


def test_ema_recursive_formula() -> None:
    """After the seed, each EMA uses the standard recursive update."""
    period = 3
    alpha = 2.0 / (period + 1)
    ema = EMA(timeframe=Timeframe.M1, period=period)
    closes = [10.0, 20.0, 30.0, 40.0, 50.0]
    for bar in make_bars(closes):
        ema.update(bar)
    expected = 20.0  # seed
    for c in closes[period:]:
        expected = alpha * c + (1 - alpha) * expected
    assert isclose(ema.value, expected, rel_tol=1e-10)  # type: ignore[arg-type]


def test_ema_batch_vs_incremental_equivalent() -> None:
    bars = make_bars([10.0 + i * 0.5 for i in range(30)])
    assert_batch_equals_incremental(lambda: EMA(timeframe=Timeframe.M1, period=10), bars)


# ─── WMA ────────────────────────────────────────────────────────────────────


def test_wma_constructor_rejects_zero_period() -> None:
    with pytest.raises(ValueError):
        WMA(timeframe=Timeframe.M1, period=0)


def test_wma_period_3_hand_calculation() -> None:
    """WMA(3) on [10, 20, 30]: (10*1 + 20*2 + 30*3) / (1+2+3) = 140/6 ≈ 23.333"""
    wma = WMA(timeframe=Timeframe.M1, period=3)
    for bar in make_bars([10.0, 20.0, 30.0]):
        wma.update(bar)
    assert isclose(wma.value, 140 / 6, rel_tol=1e-10)  # type: ignore[arg-type]


def test_wma_period_1_equals_close() -> None:
    wma = WMA(timeframe=Timeframe.M1, period=1)
    for bar in make_bars([100.0, 200.0]):
        wma.update(bar)
    assert wma.value == 200.0


def test_wma_batch_vs_incremental_equivalent() -> None:
    bars = make_bars([10.0 + i for i in range(15)])
    assert_batch_equals_incremental(lambda: WMA(timeframe=Timeframe.M1, period=4), bars)
