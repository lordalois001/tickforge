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


# ─── TradingView-style rendering (post-PR-#29 follow-up) ──────────────────


def test_pens_are_cosmetic_so_wicks_render_at_any_zoom(qapp: QApplication) -> None:
    """Regression for the post-PR-#29 visual bug: wick pen widths must
    be *cosmetic* (1 screen pixel regardless of zoom). Without this,
    a 1.0-data-unit pen at a typical M5 zoom (~7 px/bar) is ~0.005 px
    on screen → wicks invisible. Reference TradingView screenshots show
    clear hairline wicks at every zoom level, which requires cosmetic
    pens."""
    item = CandlestickItem()
    assert item._pen_bull.isCosmetic(), "bullish pen must be cosmetic"
    assert item._pen_bear.isCosmetic(), "bearish pen must be cosmetic"


def test_set_body_width_updates_current_width(qapp: QApplication) -> None:
    item = CandlestickItem()
    x = np.linspace(0, 1000, 11)
    o = np.full(11, 100.0)
    h = o + 1
    low_ = o - 1
    c = o + 0.5
    item.set_data(x, o, h, low_, c)
    original = item.current_body_width()
    assert original > 0
    item.set_body_width(original * 3)
    assert abs(item.current_body_width() - original * 3) < 1e-9


def test_doji_render_does_not_crash(qapp: QApplication) -> None:
    """Edge case: open == close (doji). The body has zero data-unit
    height; the renderer must fall back to a 1-screen-pixel line at
    the doji price instead of drawing a zero-height rect (which would
    be invisible)."""
    item = CandlestickItem()
    x = np.linspace(0, 500, 6)
    # All bars are perfect dojis.
    o = np.array([100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    c = o.copy()
    h = o + 0.5
    low_ = o - 0.5
    item.set_data(x, o, h, low_, c)
    # Bounding rect still encloses the wicks even though bodies are
    # zero-height — that's the contract the chart pane relies on.
    rect = item.boundingRect()
    assert rect.height() > 0
