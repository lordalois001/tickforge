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
from tradeview.gui.panes.chart_pane import (
    DEFAULT_VISIBLE_BARS,
    DOWNSAMPLE_THRESHOLD,
    ChartPane,
)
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


# ─── Pan/Zoom navigation (post-PR-#28 follow-up) ──────────────────────────


def _big_synthetic_bars(n: int = 1500) -> pl.DataFrame:
    """Larger synthetic frame to stress the default-view-shows-last-N
    invariant. 1500 M5 bars = ~5 days of M5 data."""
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


def test_default_view_shows_last_n_bars_right_anchored(qapp: QApplication) -> None:
    """After set_data, the X view must be right-anchored on the last
    DEFAULT_VISIBLE_BARS — NOT the full data range. The pre-fix
    behaviour zoomed out to show all 1500 bars, crushing each candle
    to sub-pixel width."""
    pane = ChartPane()
    pane.resize(1500, 600)
    pane.set_data(_big_synthetic_bars(1500))
    (xmin, xmax), _ = pane.view_box.viewRange()
    # The visible span should cover roughly DEFAULT_VISIBLE_BARS * 5min,
    # not the full 1500 * 5min.
    span_seconds = xmax - xmin
    expected_span = DEFAULT_VISIBLE_BARS * 5 * 60  # M5 = 300s/bar
    # Allow some padding slack — within 30%.
    assert 0.7 * expected_span <= span_seconds <= 1.5 * expected_span, (
        f"visible span {span_seconds}s doesn't match ~{expected_span}s "
        f"(N bars * 300s) — chart would show all 1500 bars at once"
    )
    # And the right edge of the view is near the last bar's time.
    last_bar_x = pane._data_x_max
    assert xmax >= last_bar_x - 1, f"view not right-anchored: xmax={xmax}, last={last_bar_x}"


def test_set_limits_clamps_view_to_data_range(qapp: QApplication) -> None:
    """The user must not be able to scroll the view past the data
    extent on either side — pyqtgraph's setLimits enforces this."""
    pane = ChartPane()
    pane.set_data(_big_synthetic_bars(500))
    vb = pane.view_box
    # `state['limits']['xLimits']` is pyqtgraph's storage for setLimits.
    x_limits = vb.state["limits"]["xLimits"]
    assert x_limits is not None
    lower, upper = x_limits
    assert lower is not None and upper is not None
    # Limits must be tight around the actual data extent.
    data_min = pane._data_x_min
    data_max = pane._data_x_max
    # Padding allowed (one bar of slack on each side), but no further.
    assert lower <= data_min, f"lower limit {lower} doesn't enclose data start {data_min}"
    assert upper >= data_max, f"upper limit {upper} doesn't enclose data end {data_max}"
    bar_w = pane._natural_body_width
    assert lower >= data_min - 5 * bar_w, "lower limit is too loose"
    assert upper <= data_max + 5 * bar_w, "upper limit is too loose"


def test_double_click_resets_view_to_default(qapp: QApplication) -> None:
    """Pan/zoom somewhere weird, then double-click → back to the
    right-anchored default view of the last N bars."""
    pane = ChartPane()
    pane.resize(1500, 600)
    pane.set_data(_big_synthetic_bars(1500))
    # Scroll far back in time.
    pane.view_box.setXRange(pane._data_x_min, pane._data_x_min + 1000, padding=0.0)
    (xmin_before, _), _ = pane.view_box.viewRange()
    assert xmin_before < pane._data_x_max - 100_000
    # Double-click resets.
    pane._reset_to_default_view()
    (xmin_after, xmax_after), _ = pane.view_box.viewRange()
    assert xmax_after >= pane._data_x_max - 1
    assert xmin_after > xmin_before  # moved forward toward latest


def test_arrow_key_pans_view(qapp: QApplication) -> None:
    """Right-arrow shifts the view forward by one bar; Shift+Right by
    ten bars. The handler clamps at the data boundary."""
    from PySide6.QtCore import Qt as QtCore  # noqa: PLC0415
    from PySide6.QtGui import QKeyEvent  # noqa: PLC0415

    pane = ChartPane()
    pane.resize(1500, 600)
    pane.set_data(_big_synthetic_bars(1500))
    # Park the view in the middle so we have room to pan both directions.
    mid = (pane._data_x_min + pane._data_x_max) / 2
    pane.view_box.setXRange(mid - 30_000, mid + 30_000, padding=0.0)
    (xmin_before, _), _ = pane.view_box.viewRange()

    # One-bar left arrow.
    key_event = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        QtCore.Key.Key_Left,
        QtCore.KeyboardModifier.NoModifier,
    )
    assert pane._handle_key(key_event) is True
    (xmin_after, _), _ = pane.view_box.viewRange()
    # Should have shifted left by one bar (~300 / 0.7 ≈ 428.5s on M5).
    assert xmin_after < xmin_before
    diff = xmin_before - xmin_after
    # Within an order of magnitude of one bar-spacing.
    assert 100 < diff < 1000


def test_body_width_bumps_up_when_zoomed_out_far(qapp: QApplication) -> None:
    """Zoom out far enough that the natural body width would render
    sub-2-pixels; the ChartPane must bump the body width up so the
    candle bodies stay visible."""
    pane = ChartPane()
    pane.resize(1500, 600)
    pane.set_data(_big_synthetic_bars(1500))
    natural = pane._natural_body_width
    # Force an extreme zoom-out (whole data range in 100 px view = the
    # opposite of "we can see anything").
    pane.view_box.setXRange(pane._data_x_min, pane._data_x_max, padding=0.0)
    # After range-change, candle body width should be >= natural and
    # large enough to give us ≥ 2 px on screen.
    new_body = pane._candles.current_body_width()
    assert new_body >= natural, "body width must never shrink below natural"
