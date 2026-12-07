"""Tests for VWAP and OBV."""

from __future__ import annotations

from math import isclose

from tests.unit.indicators.conftest import make_bars
from tickforge.data.types import Timeframe
from tickforge.indicators.base import assert_batch_equals_incremental
from tickforge.indicators.volume import OBV, VWAP

# ─── VWAP ──────────────────────────────────────────────────────────────────


def test_vwap_returns_none_when_volume_missing() -> None:
    v = VWAP(timeframe=Timeframe.M1)
    for bar in make_bars([100.0, 101.0], volumes=[None, None]):
        v.update(bar)
    assert v.value is None


def test_vwap_hand_calculation() -> None:
    """VWAP after two bars: (100*10 + 102*5) / (10+5) = 1510 / 15 ≈ 100.667"""
    v = VWAP(timeframe=Timeframe.M1)
    for bar in make_bars([100.0, 102.0], volumes=[10.0, 5.0]):
        v.update(bar)
    assert isclose(v.value, 1510 / 15, rel_tol=1e-10)  # type: ignore[arg-type]


def test_vwap_once_tainted_stays_none() -> None:
    """Any None volume in the cumulative window invalidates VWAP forever
    (within the same run)."""
    v = VWAP(timeframe=Timeframe.M1)
    bars = make_bars(
        [100.0, 101.0, 102.0],
        volumes=[10.0, None, 5.0],
    )
    for bar in bars:
        v.update(bar)
    assert v.value is None
    assert v.value_at(0) is None


def test_vwap_batch_vs_incremental_equivalent() -> None:
    bars = make_bars(
        [100.0 + i for i in range(15)],
        volumes=[float(i + 1) for i in range(15)],
    )
    assert_batch_equals_incremental(lambda: VWAP(timeframe=Timeframe.M1), bars)


# ─── OBV ───────────────────────────────────────────────────────────────────


def test_obv_starts_at_zero_first_bar() -> None:
    obv = OBV(timeframe=Timeframe.M1)
    obv.update(make_bars([100.0], volumes=[10.0])[0])
    assert obv.value == 0.0


def test_obv_accumulates_directionally() -> None:
    obv = OBV(timeframe=Timeframe.M1)
    bars = make_bars(
        [100.0, 101.0, 100.5, 102.0],
        volumes=[10.0, 5.0, 3.0, 7.0],
    )
    for bar in bars:
        obv.update(bar)
    # 0 (first) + 5 (up) - 3 (down) + 7 (up) = 9
    assert obv.value == 9.0


def test_obv_unchanged_close_no_contribution() -> None:
    obv = OBV(timeframe=Timeframe.M1)
    for bar in make_bars([100.0, 100.0, 100.0], volumes=[5.0, 5.0, 5.0]):
        obv.update(bar)
    assert obv.value == 0.0


def test_obv_returns_none_when_volume_missing() -> None:
    obv = OBV(timeframe=Timeframe.M1)
    for bar in make_bars([100.0, 101.0], volumes=[None, None]):
        obv.update(bar)
    assert obv.value is None


def test_obv_batch_vs_incremental_equivalent() -> None:
    bars = make_bars(
        [100.0 + (i % 3) - 1 for i in range(20)],
        volumes=[float(i + 1) for i in range(20)],
    )
    assert_batch_equals_incremental(lambda: OBV(timeframe=Timeframe.M1), bars)
