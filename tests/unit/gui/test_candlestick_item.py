"""Smoke tests for `tradeview.gui.chart.candlestick_item.CandlestickItem`.

We can't assert on pixels — these tests just verify that the item can
be constructed, that `set_data` accepts well-formed inputs without
raising, that the bounding rect tracks the data range, and that the
arity checks fire on mismatched arrays.
"""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from tradeview.gui.chart.candlestick_item import CandlestickItem


def _ohlc(n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    x = np.arange(n, dtype=float)
    o = 100.0 + np.sin(x / 5) * 3
    h = o + 1.0
    low = o - 1.0
    c = o + np.cos(x / 7) * 2
    return x, o, h, low, c


def test_set_data_with_empty_arrays_yields_zero_bounds(qapp: QApplication) -> None:
    item = CandlestickItem()
    empty = np.array([], dtype=float)
    item.set_data(empty, empty, empty, empty, empty)
    rect = item.boundingRect()
    assert rect.width() == 0
    assert rect.height() == 0


def test_set_data_with_real_bars_produces_nonzero_bounds(qapp: QApplication) -> None:
    item = CandlestickItem()
    x, o, h, low, c = _ohlc(200)
    item.set_data(x, o, h, low, c)
    rect = item.boundingRect()
    assert rect.width() > 0
    assert rect.height() > 0
    # The Y range should at least span the data's low..high spread.
    assert rect.top() <= float(low.min())
    assert rect.bottom() >= float(h.max())


def test_set_data_rejects_length_mismatch(qapp: QApplication) -> None:
    item = CandlestickItem()
    x = np.arange(5, dtype=float)
    bad = np.arange(4, dtype=float)
    ok = np.arange(5, dtype=float)
    with pytest.raises(ValueError, match="length mismatch"):
        item.set_data(x, bad, ok, ok, ok)


def test_body_width_ratio_validation(qapp: QApplication) -> None:
    with pytest.raises(ValueError, match="body_width_ratio"):
        CandlestickItem(body_width_ratio=0.0)
    with pytest.raises(ValueError, match="body_width_ratio"):
        CandlestickItem(body_width_ratio=1.5)
