"""Tests for `tradeview.gui.chart.crosshair`.

The `snap_index` math is pure and gets the strict tests. The full
Crosshair object is smoke-tested: attach to a real `PlotItem`, push
data, no exceptions.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pyqtgraph as pg
import pytest
from PySide6.QtWidgets import QApplication

from tradeview.gui.chart.crosshair import Crosshair, OHLCRecord, format_ohlc


@pytest.fixture
def plot_widget(qapp: QApplication) -> pg.PlotWidget:
    """Keep the PlotWidget alive for the duration of the test —
    returning just its PlotItem would let shiboken garbage-collect the
    underlying ViewBox between fixture setup and test body."""
    return pg.PlotWidget()


def _times(n: int) -> list[datetime]:
    base = datetime(2024, 1, 1, tzinfo=UTC)
    return [base + timedelta(seconds=i) for i in range(n)]


def test_snap_index_returns_none_for_empty(plot_widget: pg.PlotWidget) -> None:
    ch = Crosshair(plot_widget.getPlotItem())
    assert ch.snap_index(42.0) is None


def test_snap_index_picks_nearest(plot_widget: pg.PlotWidget) -> None:
    ch = Crosshair(plot_widget.getPlotItem())
    x = np.array([0.0, 10.0, 20.0, 30.0])
    o = h = low = c = np.zeros_like(x)
    ch.set_data(x, o, h, low, c, None, _times(4))
    assert ch.snap_index(11.0) == 1
    assert ch.snap_index(16.0) == 2
    assert ch.snap_index(-5.0) == 0
    assert ch.snap_index(999.0) == 3


def test_set_data_rejects_length_mismatch(plot_widget: pg.PlotWidget) -> None:
    ch = Crosshair(plot_widget.getPlotItem())
    x = np.arange(5, dtype=float)
    bad = np.arange(4, dtype=float)
    ok = np.arange(5, dtype=float)
    with pytest.raises(ValueError, match="length mismatch"):
        ch.set_data(x, bad, ok, ok, ok, None, _times(5))


def test_set_data_rejects_times_length_mismatch(plot_widget: pg.PlotWidget) -> None:
    ch = Crosshair(plot_widget.getPlotItem())
    x = np.arange(5, dtype=float)
    ok = np.arange(5, dtype=float)
    with pytest.raises(ValueError, match="times length"):
        ch.set_data(x, ok, ok, ok, ok, None, _times(4))


def test_format_ohlc_renders_compact_oneliner() -> None:
    rec = OHLCRecord(
        x=0,
        time=datetime(2024, 3, 4, 9, 30, 15, tzinfo=UTC),
        open_=18000.25,
        high=18012.50,
        low=17995.75,
        close=18007.00,
        volume=1500.0,
    )
    s = format_ohlc(rec)
    assert "2024-03-04 09:30:15" in s
    assert "O" in s and "H" in s and "L" in s and "C" in s and "V" in s
    # Phase-4-UI restyle: 2-decimal prices + K/M-suffix volume.
    assert "18000.25" in s
    assert "1.5K" in s


def test_format_ohlc_without_volume() -> None:
    rec = OHLCRecord(
        x=0,
        time=datetime(2024, 1, 1, tzinfo=UTC),
        open_=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        volume=None,
    )
    s = format_ohlc(rec)
    assert "V" not in s
