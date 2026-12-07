"""Tests for RSI / MACD — properties + equivalence + hand references."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.unit.indicators.conftest import make_bars
from tickforge.data.types import Timeframe
from tickforge.indicators.base import assert_batch_equals_incremental
from tickforge.indicators.oscillators import MACD, RSI

# ─── RSI ────────────────────────────────────────────────────────────────────


def test_rsi_constructor_rejects_zero_period() -> None:
    with pytest.raises(ValueError):
        RSI(timeframe=Timeframe.M1, period=0)


def test_rsi_constant_prices_after_warmup_is_undefined_or_50() -> None:
    """If all closes are equal, gain=loss=0 for every step. Our convention:
    avg_loss=0 → emit 100. Strategies dealing with no-movement series
    should know to None-check first."""
    rsi = RSI(timeframe=Timeframe.M1, period=14)
    for bar in make_bars([100.0] * 30):
        rsi.update(bar)
    # All gains and losses zero -> avg_loss == 0 -> 100 by our convention.
    assert rsi.value == 100.0


def test_rsi_strictly_rising_prices_is_100() -> None:
    """Strictly increasing closes: no losses -> avg_loss = 0 -> RSI = 100."""
    rsi = RSI(timeframe=Timeframe.M1, period=14)
    for bar in make_bars([100.0 + i for i in range(30)]):
        rsi.update(bar)
    assert rsi.value == 100.0


def test_rsi_strictly_falling_prices_is_0() -> None:
    rsi = RSI(timeframe=Timeframe.M1, period=14)
    for bar in make_bars([100.0 - i * 0.5 for i in range(30)]):
        rsi.update(bar)
    # Wilder-smoothed, all losses no gains -> avg_gain stays at 0 -> RS=0 -> RSI=0
    assert rsi.value == 0.0


def test_rsi_returns_none_during_warmup() -> None:
    rsi = RSI(timeframe=Timeframe.M1, period=5)
    # First close has no previous close → None. Then 5 gains needed for seed.
    bars = make_bars([100.0, 101.0, 102.0])
    for bar in bars:
        rsi.update(bar)
    assert rsi.value is None


def test_rsi_batch_vs_incremental_equivalent() -> None:
    bars = make_bars(
        [100.0 + (i % 5) - 2 for i in range(40)]  # zigzag
    )
    assert_batch_equals_incremental(lambda: RSI(timeframe=Timeframe.M1, period=14), bars)


@given(
    closes=st.lists(
        st.floats(min_value=10.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
        min_size=20,
        max_size=80,
    )
)
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=20)
def test_property_rsi_in_range_0_to_100(closes: list[float]) -> None:
    """For any well-formed price series, every emitted RSI value is in [0, 100]."""
    rsi = RSI(timeframe=Timeframe.M1, period=14)
    for bar in make_bars(closes):
        rsi.update(bar)
    for v in [v for v in rsi._history if v is not None]:  # type: ignore[attr-defined]
        assert 0.0 <= v <= 100.0


# ─── MACD ───────────────────────────────────────────────────────────────────


def test_macd_constructor_validates_fast_lt_slow() -> None:
    with pytest.raises(ValueError):
        MACD(timeframe=Timeframe.M1, fast=26, slow=12, signal=9)


def test_macd_constructor_rejects_zero_periods() -> None:
    with pytest.raises(ValueError):
        MACD(timeframe=Timeframe.M1, fast=0, slow=12, signal=9)


def test_macd_returns_none_during_warmup() -> None:
    macd = MACD(timeframe=Timeframe.M1, fast=2, slow=5, signal=3)
    for bar in make_bars([100.0, 101.0]):
        macd.update(bar)
    assert macd.value is None  # not enough for slow EMA seed


def test_macd_batch_vs_incremental_equivalent() -> None:
    # Need enough bars for slow(26) + signal(9) seeding = 34+ bars minimum.
    bars = make_bars([100.0 + (i * 0.3) - (i % 7) for i in range(80)])
    assert_batch_equals_incremental(lambda: MACD(timeframe=Timeframe.M1), bars)


def test_macd_histogram_positive_during_acceleration() -> None:
    """When price accelerates upward, the MACD line moves faster than the
    signal line and the histogram goes positive. Flat-linear uptrends
    converge to histogram=0; we need an acceleration to see the sign."""
    macd = MACD(timeframe=Timeframe.M1, fast=3, slow=6, signal=3)
    # Linear ramp first, then accelerate.
    closes = [100.0 + i * 0.5 for i in range(20)] + [110.0 + i * 2.0 for i in range(10)]
    for bar in make_bars(closes):
        macd.update(bar)
    final = macd.value
    assert final is not None
    assert final > 0  # histogram positive while acceleration is in progress
