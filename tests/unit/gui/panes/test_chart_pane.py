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

from tradeview.backtest.types import Fill, OrderSide, Trade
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


# ─── Phase 5c Part 2: Trade-Replay-Mode ───────────────────────────────────


def _trade() -> Trade:
    return Trade(
        entry=Fill(
            order_id=1,
            time=datetime(2024, 2, 1, tzinfo=UTC),
            symbol="TEST",
            side=OrderSide.BUY,
            qty=1,
            price=100.0,
            commission=0.0,
            slippage=0.0,
        ),
        exit=Fill(
            order_id=2,
            time=datetime(2024, 2, 1, 0, 5, tzinfo=UTC),
            symbol="TEST",
            side=OrderSide.SELL,
            qty=1,
            price=105.0,
            commission=0.0,
            slippage=0.0,
        ),
        qty=1,
        point_value=50.0,
    )


def test_enter_trade_replay_mode_adds_items(qapp: QApplication) -> None:
    pane = ChartPane()
    assert pane.trade_replay_active is False
    pane.enter_trade_replay_mode(_trade())
    assert pane.trade_replay_active is True
    # Lines and markers are now on the plot. They start hidden until
    # set_replay_*_level is called.
    assert pane._sl_line is not None
    assert pane._tp_line is not None
    assert pane._entry_marker is not None
    assert pane._exit_marker is not None
    assert pane._sl_line.isVisible() is False
    assert pane._tp_line.isVisible() is False


def test_set_replay_sl_tp_levels(qapp: QApplication) -> None:
    pane = ChartPane()
    pane.enter_trade_replay_mode(_trade())
    pane.set_replay_sl_level(95.0)
    pane.set_replay_tp_level(108.0)
    assert pane._sl_line is not None
    assert pane._tp_line is not None
    assert pane._sl_line.value() == 95.0
    assert pane._tp_line.value() == 108.0
    assert pane._sl_line.isVisible() is True
    assert pane._tp_line.isVisible() is True


def test_exit_trade_replay_mode_removes_items(qapp: QApplication) -> None:
    pane = ChartPane()
    pane.enter_trade_replay_mode(_trade())
    pane.exit_trade_replay_mode()
    assert pane.trade_replay_active is False
    assert pane._sl_line is None
    assert pane._tp_line is None
    assert pane._entry_marker is None
    assert pane._exit_marker is None


def test_set_replay_levels_is_noop_when_not_in_replay_mode(qapp: QApplication) -> None:
    """Outside of replay mode the setters silently do nothing."""
    pane = ChartPane()
    pane.set_replay_sl_level(95.0)
    pane.set_replay_tp_level(108.0)
    assert pane._sl_line is None
    assert pane._tp_line is None


def test_enter_trade_replay_mode_is_idempotent(qapp: QApplication) -> None:
    pane = ChartPane()
    pane.enter_trade_replay_mode(_trade())
    first_sl = pane._sl_line
    pane.enter_trade_replay_mode(_trade())  # double-call
    assert pane._sl_line is first_sl  # not recreated
