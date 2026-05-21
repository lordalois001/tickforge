"""Tests for `tradeview.gui.chart.downsample`.

Pure-logic tests — no Qt involvement, no fixtures needed.
"""

from __future__ import annotations

import numpy as np
import pytest

from tradeview.gui.chart.downsample import every_nth, lttb


def _ohlc(n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    x = np.arange(n, dtype=float)
    o = 100.0 + np.sin(x / 7) * 5
    h = o + 0.5
    low = o - 0.5
    c = o + np.cos(x / 5) * 2
    return x, o, h, low, c


# ─── every_nth ─────────────────────────────────────────────────────────────


def test_every_nth_returns_input_when_already_short() -> None:
    x, o, h, low, c = _ohlc(50)
    rx, ro, rh, rlow, rc = every_nth(x, o, h, low, c, target=100)
    assert rx is x  # no copy when no decimation
    assert ro is o
    assert rh is h
    assert rlow is low
    assert rc is c


def test_every_nth_preserves_endpoints() -> None:
    x, o, h, low, c = _ohlc(10_000)
    rx, *_ = every_nth(x, o, h, low, c, target=200)
    assert rx[0] == x[0]
    assert rx[-1] == x[-1]


def test_every_nth_count_close_to_target() -> None:
    x, o, h, low, c = _ohlc(10_000)
    rx, *_ = every_nth(x, o, h, low, c, target=200)
    # Stride = 10_000 // 200 = 50; len ≈ 200 (+1 endpoint guard).
    assert 200 <= rx.shape[0] <= 205


def test_every_nth_rejects_non_positive_target() -> None:
    x, o, h, low, c = _ohlc(50)
    with pytest.raises(ValueError, match="target must be > 0"):
        every_nth(x, o, h, low, c, target=0)


# ─── lttb ──────────────────────────────────────────────────────────────────


def test_lttb_returns_input_when_already_short() -> None:
    x, o, h, low, c = _ohlc(50)
    rx, *_ = lttb(x, o, h, low, c, target=200)
    assert rx is x


def test_lttb_preserves_endpoints_and_count() -> None:
    x, o, h, low, c = _ohlc(10_000)
    rx, *_ = lttb(x, o, h, low, c, target=500)
    assert rx.shape[0] == 500
    assert rx[0] == x[0]
    assert rx[-1] == x[-1]


def test_lttb_indices_are_monotonic() -> None:
    x, o, h, low, c = _ohlc(10_000)
    rx, *_ = lttb(x, o, h, low, c, target=500)
    assert np.all(np.diff(rx) > 0)


def test_lttb_rejects_target_below_three() -> None:
    x, o, h, low, c = _ohlc(100)
    with pytest.raises(ValueError, match="target must be > 2"):
        lttb(x, o, h, low, c, target=2)
