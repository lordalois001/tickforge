"""Smoke tests for `ChartPane` and `VolumePane`.

We instantiate, push small synthetic frames, and verify the pane
doesn't crash and reports the right empty-state behaviour. Pixel-
perfect verification is out of scope — that's the screenshot job in
the validation script at PR time.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from PySide6.QtWidgets import QApplication

from tradeview.data.types import BAR_SCHEMA, Timeframe
from tradeview.gui.panes.chart_pane import DOWNSAMPLE_THRESHOLD, ChartPane
from tradeview.gui.panes.volume_pane import VolumePane


def _synthetic_bars(n: int) -> pl.DataFrame:
    start = datetime(2024, 2, 1, tzinfo=UTC)
    rows = [
        {
            "time": start + timedelta(minutes=5 * i),
            "symbol": "TEST",
            "timeframe": Timeframe.M5.value,
            "open": 100.0 + (i % 5),
            "high": 100.0 + (i % 5) + 0.5,
            "low": 100.0 + (i % 5) - 0.5,
            "close": 100.0 + (i % 5) + (0.25 if i % 2 == 0 else -0.25),
            "volume": 1000.0 + i * 10,
            "tick_count": 50 + i,
            "buy_volume": None,
            "sell_volume": None,
            "vwap": None,
        }
        for i in range(n)
    ]
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


# ─── ChartPane ─────────────────────────────────────────────────────────────


def test_chart_pane_starts_with_empty_state_hidden(qapp: QApplication) -> None:
    pane = ChartPane()
    # Nothing pushed yet — empty label should not be visible.
    assert pane._empty_label.isHidden()


def test_chart_pane_set_data_renders_without_crash(qapp: QApplication) -> None:
    pane = ChartPane()
    pane.set_data(_synthetic_bars(50))
    # Empty state must be hidden after a successful render.
    assert pane._empty_label.isHidden()


def test_chart_pane_empty_frame_shows_message(qapp: QApplication) -> None:
    pane = ChartPane()
    pane.set_data(pl.DataFrame(schema=BAR_SCHEMA))
    assert not pane._empty_label.isHidden()
    assert pane._empty_label.text() != ""


def test_chart_pane_set_empty_state_message(qapp: QApplication) -> None:
    pane = ChartPane()
    pane.set_empty_state("No data for NQ_100 in this range.\nRun: tradeview ingest dukascopy …")
    assert not pane._empty_label.isHidden()
    assert "NQ_100" in pane._empty_label.text()


def test_chart_pane_downsamples_large_frames(qapp: QApplication) -> None:
    """A frame exceeding DOWNSAMPLE_THRESHOLD should be drawn via the
    LTTB pipeline without raising. We don't assert on the rendered
    point count — just that the call completes and the empty state
    is hidden."""
    pane = ChartPane()
    pane.set_data(_synthetic_bars(DOWNSAMPLE_THRESHOLD + 500))
    assert pane._empty_label.isHidden()


# ─── VolumePane ────────────────────────────────────────────────────────────


def test_volume_pane_starts_empty(qapp: QApplication) -> None:
    pane = VolumePane()
    assert pane is not None  # smoke: no crash


def test_volume_pane_set_data_does_not_crash(qapp: QApplication) -> None:
    pane = VolumePane()
    pane.set_data(_synthetic_bars(50))


def test_volume_pane_set_data_empty_frame(qapp: QApplication) -> None:
    pane = VolumePane()
    pane.set_data(pl.DataFrame(schema=BAR_SCHEMA))


def test_volume_pane_x_links_to_chart_pane(qapp: QApplication) -> None:
    chart = ChartPane()
    vol = VolumePane(link_view=chart.view_box)
    # Just confirm the linking call landed; pyqtgraph stores the
    # linked view internally — the absence of an exception is the
    # check.
    assert vol is not None
    chart_box = chart.view_box
    vol_box = vol.getPlotItem().getViewBox()
    assert vol_box.linkedView(0) is chart_box


@pytest.mark.parametrize("n", [1, 5, 100])
def test_chart_pane_handles_various_sizes(qapp: QApplication, n: int) -> None:
    pane = ChartPane()
    pane.set_data(_synthetic_bars(n))
