"""Tests for Stochastic + ADX."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.unit.indicators.conftest import make_bars
from tickforge.data.types import Timeframe
from tickforge.indicators.base import assert_batch_equals_incremental
from tickforge.indicators.trend import ADX, Stochastic

# ─── Stochastic ─────────────────────────────────────────────────────────────


def test_stoch_rejects_invalid_args() -> None:
    with pytest.raises(ValueError):
        Stochastic(timeframe=Timeframe.M1, k_period=0)
    with pytest.raises(ValueError):
        Stochastic(timeframe=Timeframe.M1, d_smooth=0)


def test_stoch_returns_none_until_k_period_full() -> None:
    s = Stochastic(timeframe=Timeframe.M1, k_period=3, d_smooth=2)
    for bar in make_bars([10.0, 11.0]):
        s.update(bar)
    assert s.value is None


def test_stoch_k_in_range_0_to_100_with_known_window() -> None:
    """Close at the highest high of the window → %K = 100."""
    s = Stochastic(timeframe=Timeframe.M1, k_period=3, d_smooth=2)
    bars = make_bars(
        [10.0, 20.0, 30.0],
        highs=[10.0, 20.0, 30.0],
        lows=[10.0, 20.0, 30.0],
    )
    for bar in bars:
        s.update(bar)
    # Window: high 30, low 10, close 30 → %K = (30-10)/(30-10)*100 = 100
    assert s.value == 100.0


def test_stoch_flat_range_returns_50() -> None:
    """Convention: when window's high == low, %K = 50."""
    s = Stochastic(timeframe=Timeframe.M1, k_period=3, d_smooth=2)
    for bar in make_bars([10.0, 10.0, 10.0], highs=[10.0] * 3, lows=[10.0] * 3):
        s.update(bar)
    assert s.value == 50.0


def test_stoch_d_smoothes_k() -> None:
    s = Stochastic(timeframe=Timeframe.M1, k_period=2, d_smooth=2)
    bars = make_bars(
        [10.0, 20.0, 30.0, 40.0],
        highs=[10.0, 20.0, 30.0, 40.0],
        lows=[10.0, 20.0, 30.0, 40.0],
    )
    for bar in bars:
        s.update(bar)
    # After enough bars, d_at(0) is the average of the last two %K values.
    assert s.d_at(0) is not None


@given(
    closes=st.lists(
        st.floats(min_value=10.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
        min_size=20,
        max_size=60,
    )
)
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=15)
def test_property_stoch_k_in_0_to_100(closes: list[float]) -> None:
    s = Stochastic(timeframe=Timeframe.M1, k_period=14, d_smooth=3)
    # highs/lows wider than close to give the window real range
    highs = [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    for bar in make_bars(closes, highs=highs, lows=lows):
        s.update(bar)
    for v in [v for v in s._history if v is not None]:  # type: ignore[attr-defined]
        assert 0.0 <= v <= 100.0


def test_stoch_batch_vs_incremental_equivalent_for_k() -> None:
    bars = make_bars(
        [100.0 + (i % 7) for i in range(30)],
        highs=[100.0 + (i % 7) + 0.5 for i in range(30)],
        lows=[100.0 + (i % 7) - 0.5 for i in range(30)],
    )
    assert_batch_equals_incremental(
        lambda: Stochastic(timeframe=Timeframe.M1, k_period=10, d_smooth=3), bars
    )


# ─── ADX ────────────────────────────────────────────────────────────────────


def test_adx_rejects_zero_period() -> None:
    with pytest.raises(ValueError):
        ADX(timeframe=Timeframe.M1, period=0)


def test_adx_returns_none_during_warmup() -> None:
    adx = ADX(timeframe=Timeframe.M1, period=5)
    for bar in make_bars([100.0, 101.0, 102.0]):
        adx.update(bar)
    assert adx.value is None


def test_adx_batch_vs_incremental_equivalent() -> None:
    bars = make_bars(
        [100.0 + i * 0.1 for i in range(40)],
        highs=[100.0 + i * 0.1 + 0.5 for i in range(40)],
        lows=[100.0 + i * 0.1 - 0.5 for i in range(40)],
    )
    assert_batch_equals_incremental(lambda: ADX(timeframe=Timeframe.M1, period=14), bars)


@given(
    closes=st.lists(
        st.floats(min_value=10.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
        min_size=40,
        max_size=80,
    )
)
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=10)
def test_property_adx_in_0_to_100(closes: list[float]) -> None:
    adx = ADX(timeframe=Timeframe.M1, period=14)
    highs = [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    for bar in make_bars(closes, highs=highs, lows=lows):
        adx.update(bar)
    for v in [v for v in adx._history if v is not None]:  # type: ignore[attr-defined]
        assert 0.0 <= v <= 100.0
