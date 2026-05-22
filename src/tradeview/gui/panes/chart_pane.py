"""The main candle chart pane.

Composes:

* `pg.PlotWidget` styled via `tradeview.gui.theme`.
* `CandlestickItem` for OHLC rendering.
* `Crosshair` that publishes hover events to the `ohlc_label`.
* A centered `QLabel` overlay that shows a "no data — run `tradeview
  ingest dukascopy ...`" hint when the underlying frame is empty.

Public API:

* `set_data(df)` — Polars DataFrame in `BAR_SCHEMA`. Empty → empty state.
* `set_empty_state(symbol, range_)` — explicit "no bars in range"
  message. Called by the main window when the load resolved
  successfully but returned no rows.
* `view_box` — pass-through to `PlotItem.getViewBox()` so the
  `VolumePane` can sync its X-range.

Performance: when the visible bar count exceeds `DOWNSAMPLE_THRESHOLD`,
the data goes through `lttb()` before reaching the candlestick item.
Below the threshold we render the full series — at 10 k bars our
candlestick item paints in well under one frame.
"""

from __future__ import annotations

from datetime import datetime

import numpy as np
import polars as pl
import pyqtgraph as pg
from numpy.typing import NDArray
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QStackedLayout, QWidget

from tradeview.backtest.types import OrderSide, Trade
from tradeview.data.types import Bar
from tradeview.gui.chart.candlestick_item import CandlestickItem
from tradeview.gui.chart.crosshair import Crosshair, OHLCRecord, format_ohlc
from tradeview.gui.chart.datetime_axis import DateTimeAxisItem
from tradeview.gui.chart.downsample import lttb
from tradeview.gui.theme import colors, fonts, style_plot_widget

__all__ = ["DEFAULT_VISIBLE_BARS", "DOWNSAMPLE_THRESHOLD", "ChartPane"]


DOWNSAMPLE_THRESHOLD = 10_000

# How many bars the chart shows by default after a fresh `set_data`.
# 200 is the TradingView-ish sweet spot at typical chart widths
# (1200-1600 px) — bars stay readable (≥ 4 px wide on M5/M15) without
# being so few that context is lost. User pans/zooms freely from there.
DEFAULT_VISIBLE_BARS = 200

# Minimum candle-body width in screen pixels. Below this, bodies look
# like vertical lines and the bull/bear colour signal is lost. The
# ChartPane bumps the body width back up to this threshold when the
# user zooms out far enough that the natural data-unit width would
# render sub-2-pixel.
_MIN_BODY_PX = 2.0


def _df_to_arrays(
    df: pl.DataFrame,
) -> tuple[
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64] | None,
    list[datetime],
]:
    """Pull OHLCV arrays + parallel times list out of a BAR_SCHEMA df."""
    x = np.asarray(df["time"].dt.timestamp("ms").to_numpy() / 1000.0, dtype=np.float64)
    o = np.asarray(df["open"].to_numpy(), dtype=np.float64)
    h = np.asarray(df["high"].to_numpy(), dtype=np.float64)
    low_ = np.asarray(df["low"].to_numpy(), dtype=np.float64)
    c = np.asarray(df["close"].to_numpy(), dtype=np.float64)
    if "volume" in df.columns:
        vol_np = df["volume"].fill_null(0.0).to_numpy().astype(np.float64, copy=False)
        v: NDArray[np.float64] | None = np.asarray(vol_np, dtype=np.float64)
    else:
        v = None
    times = list(df["time"].to_list())
    return x, o, h, low_, c, v, times


class ChartPane(QWidget):
    """Container widget: the PlotWidget + a centered empty-state label.

    Uses a `QStackedLayout` with stacking mode `StackAll` so the label
    can overlay the plot widget when the data is empty without
    swapping pages.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Inject our DateTime-aware bottom axis from the start; pyqtgraph
        # locks the axis item at construction time.
        self._plot_widget = pg.PlotWidget(
            axisItems={"bottom": DateTimeAxisItem(orientation="bottom")}
        )
        style_plot_widget(self._plot_widget)
        self._plot_item: pg.PlotItem = self._plot_widget.getPlotItem()
        # Move the Y axis to the right — TradingView convention. Hide
        # the default left axis, show the right axis with the same tick
        # text colour as the rest of the chart.
        self._plot_item.hideAxis("left")
        self._plot_item.showAxis("right")
        right_axis = self._plot_item.getAxis("right")
        if right_axis is not None:
            right_axis.setPen(colors.border_subtle)
            right_axis.setTextPen(colors.text_secondary)
        # Dimmer gridlines so they read as a guide, not a contender for
        # attention with the candles. style_plot_widget set alpha=0.12
        # — we step that down to 0.06 here.
        self._plot_widget.showGrid(x=True, y=True, alpha=0.06)
        self._candles = CandlestickItem()
        self._plot_item.addItem(self._candles)
        self._crosshair = Crosshair(self._plot_item)

        # Current-price marker: a small TextItem anchored at the last
        # close. Updated by `set_data`. Yellow border to match the
        # accent-on-axis style of TradingView's last-price tag.
        self._current_price = pg.TextItem(
            text="",
            color=colors.text_primary,
            border=pg.mkPen(QColor(colors.warning), width=1),
            fill=pg.mkBrush(QColor(colors.bg_elevated)),
            anchor=(0.0, 0.5),
        )
        self._current_price.setZValue(20)
        self._plot_item.addItem(self._current_price, ignoreBounds=True)
        self._current_price.hide()

        # OHLC info box. Lives as a child of the plot widget so its
        # Qt-side position is independent of the chart's view-coords.
        # Reposition logic in `resizeEvent` keeps it pinned top-centre.
        self._ohlc_label = QLabel("", parent=self._plot_widget)
        self._ohlc_label.setStyleSheet(
            f"""
            color: {colors.text_primary};
            background: {colors.bg_elevated};
            padding: 6px 12px;
            border: 1px solid {colors.border_accent};
            border-radius: 4px;
            font-family: "{fonts.mono.family}";
            font-size: {fonts.mono.size_px}px;
            """
        )
        self._ohlc_label.hide()
        self._crosshair.on_hover = self._on_hover

        # Empty-state overlay: a centered label parented to the plot
        # widget (not the stacked layout) so it always paints on top of
        # pyqtgraph's plot area. We size it manually on every show.
        self._empty_label = QLabel("", parent=self._plot_widget)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet(
            f"""
            color: {colors.text_primary};
            background: {colors.bg_secondary};
            border: 1px solid {colors.border_default};
            padding: 16px 24px;
            font-family: "{fonts.body.family}";
            font-size: {fonts.body.size_px + 2}px;
            """
        )
        self._empty_label.hide()

        layout = QStackedLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._plot_widget)
        self.setLayout(layout)

        # ─── Pan/zoom navigation state ────────────────────────────────
        # The data extent of the last `set_data` call — used by
        # double-click reset, by `setLimits` so the user can't scroll
        # into the future / before the data starts, and by the dynamic
        # body-width recomputation on view-range changes.
        self._data_x_min: float = 0.0
        self._data_x_max: float = 0.0
        self._default_visible_bars: int = DEFAULT_VISIBLE_BARS
        # Suppress recursion: `_on_range_changed` may bump the candle
        # body width, which doesn't change the view range but pyqtgraph
        # can still re-emit on its own — guard with a flag.
        self._in_range_change: bool = False
        # Default body width chosen for the current data (median gap).
        self._natural_body_width: float = 1.0

        # Mouse mode: left-button drag pans, no rubber-band zoom (which
        # is the pyqtgraph default if MouseEnabled is off). Set it
        # explicitly so future-Qt-version defaults can't drift it.
        vb = self.view_box
        vb.setMouseEnabled(x=True, y=True)
        vb.setMouseMode(pg.ViewBox.PanMode)
        # Recompute body width whenever the view range changes.
        vb.sigRangeChanged.connect(self._on_range_changed)

        # Keyboard focus so arrow-key panning works when the plot
        # widget is clicked (not just the parent main window).
        self._plot_widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._plot_widget.installEventFilter(self)

        # ─── Phase 5c Part 2: Trade-Replay-Mode items (created once,
        # added/removed from the plot on enter/exit) ─────────────────
        self._trade_replay_active: bool = False
        self._sl_line: pg.InfiniteLine | None = None
        self._tp_line: pg.InfiniteLine | None = None
        self._entry_marker: pg.ScatterPlotItem | None = None
        self._exit_marker: pg.ScatterPlotItem | None = None

    # ─── public API ──────────────────────────────────────────────────

    @property
    def view_box(self) -> pg.ViewBox:
        return self._plot_item.getViewBox()

    @property
    def plot_item(self) -> pg.PlotItem:
        """Underlying ``PlotItem`` — for callers that need to ``addItem``
        a graphics object alongside the candles (e.g. the Phase-5
        trade-marker overlay)."""
        return self._plot_item

    def set_data(self, df: pl.DataFrame, *, default_visible_bars: int | None = None) -> None:
        """Render `df` (BAR_SCHEMA Polars frame). Empty df → empty state.

        The X view starts right-anchored on the last ``default_visible_bars``
        (default ``DEFAULT_VISIBLE_BARS = 200``) — TradingView-style. The
        user pans/zooms from there; double-click resets. ``setLimits``
        clamps the view so it can't scroll past the data on either side.
        """
        if df.height == 0:
            self._show_empty_state("No bars to display.")
            return
        n_visible = (
            default_visible_bars if default_visible_bars is not None else self._default_visible_bars
        )
        self._default_visible_bars = n_visible

        x, o, h, low_, c, v, times = _df_to_arrays(df)
        if x.shape[0] > DOWNSAMPLE_THRESHOLD:
            x, o, h, low_, c = lttb(x, o, h, low_, c, DOWNSAMPLE_THRESHOLD)
            # Snap times back to whatever subset lttb picked. Because
            # lttb selects indices that we don't surface, we recompute
            # by nearest-time match. The candle item draws on `x`; the
            # crosshair just needs a timestamp per visible candle.
            times = self._times_at(x, times_full=times)
            if v is not None:
                v = np.interp(x, _x_full := np.asarray(_df_to_arrays(df)[0]), v)
                del _x_full  # appease lint; np.interp computed already
        self._candles.set_data(x, o, h, low_, c)
        self._crosshair.set_data(x, o, h, low_, c, v, times)
        self._natural_body_width = self._candles.current_body_width()

        # Record data extent for setLimits + double-click reset.
        self._data_x_min = float(x.min())
        self._data_x_max = float(x.max())

        # Clamp the view so the user can't scroll past the data on
        # either side. A small padding lets the right-most candle's
        # right edge stay visible at the boundary instead of being
        # clipped flush to the axis.
        vb = self.view_box
        pad = self._natural_body_width  # one bar's worth of slack
        vb.setLimits(
            xMin=self._data_x_min - pad,
            xMax=self._data_x_max + pad,
        )

        # Right-anchored default view: last `n_visible` bars.
        self._reset_to_default_view()

        # Y-axis tracks the visible X slice rather than the whole data
        # range — without this the chart shows the full month's price
        # extremes regardless of where the user has panned/zoomed.
        vb.setAutoVisible(y=True)
        vb.enableAutoRange(axis="y", enable=True)

        # Current-price tag at the last close.
        last_x = float(x[-1])
        last_c = float(c[-1])
        self._current_price.setText(f" {last_c:.2f} ")
        self._current_price.setPos(last_x, last_c)
        self._current_price.show()
        self._hide_empty_state()

    def _reset_to_default_view(self) -> None:
        """Right-anchor the X view to the last ``_default_visible_bars``.

        Used by both ``set_data`` (initial render) and the double-click
        handler.
        """
        if self._data_x_max <= self._data_x_min:
            return
        bar_w = self._natural_body_width or 1.0
        # `body_width = median_gap * ratio`, so the implied bar-spacing
        # is `body_width / ratio`. We want exactly `n_visible` bars
        # of spacing visible. Approximate `gap = body_width / 0.7`
        # (the default body_width_ratio) — close enough for view
        # framing.
        bar_spacing = bar_w / 0.7
        visible_span = bar_spacing * self._default_visible_bars
        x_max = self._data_x_max + bar_w  # one bar of right-side slack
        x_min = max(self._data_x_min, x_max - visible_span)
        self._plot_item.setXRange(x_min, x_max, padding=0.0)

    def set_empty_state(self, message: str) -> None:
        """Explicit empty state — called by the main window when a load
        succeeded but returned zero rows."""
        self._show_empty_state(message)

    def auto_scale(self) -> None:
        """Reset both axes to the data range. Bound to the chart's
        context-menu "Auto-Scale" action and to the host's button."""
        self._plot_item.enableAutoRange(axis="xy", enable=True)

    # ─── Pan/zoom navigation (post-PR-#28 follow-up) ─────────────────

    def _on_range_changed(self, _view_box: pg.ViewBox, _ranges: object) -> None:
        """Recompute candle body width so bodies stay >= 2 screen px.

        Pyqtgraph's `viewPixelSize()` returns ``(dx_per_px, dy_per_px)``
        in data units. Multiply by the desired min-pixel-width to get
        the min-data-width that produces ≥ ``_MIN_BODY_PX`` on screen.
        We pick the larger of (natural body width, min-screen width)
        so zooming in still shows the natural ratio.
        """
        if self._in_range_change or self._data_x_max <= self._data_x_min:
            return
        self._in_range_change = True
        try:
            px_x, _px_y = self.view_box.viewPixelSize()
            if px_x <= 0:
                return
            min_data_width = px_x * _MIN_BODY_PX / 0.7  # body = gap * 0.7
            target_body = max(self._natural_body_width, min_data_width * 0.7)
            self._candles.set_body_width(target_body)
        finally:
            self._in_range_change = False

    def eventFilter(self, obj: object, event: object) -> bool:  # noqa: N802 — Qt API
        """Catch mouse-double-click + wheel + key events on the plot widget.

        Using an event filter rather than subclassing PlotWidget keeps
        the ChartPane self-contained — we don't need a third widget type
        in the module just to attach a few overrides.
        """
        from PySide6.QtCore import QEvent  # noqa: PLC0415
        from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent  # noqa: PLC0415

        if obj is self._plot_widget and isinstance(event, QEvent):
            etype = event.type()
            if etype == QEvent.Type.MouseButtonDblClick and isinstance(event, QMouseEvent):
                self._reset_to_default_view()
                return True
            if (
                etype == QEvent.Type.Wheel
                and isinstance(event, QWheelEvent)
                and self._handle_wheel(event)
            ):
                return True
            if (
                etype == QEvent.Type.KeyPress
                and isinstance(event, QKeyEvent)
                and self._handle_key(event)
            ):
                return True
        return super().eventFilter(obj, event)  # type: ignore[arg-type]

    def _handle_wheel(self, event: object) -> bool:
        """Default wheel zooms X-only; Cmd/Ctrl+wheel zooms Y-only.

        Returning ``True`` consumes the event so pyqtgraph's default
        (both-axis zoom) doesn't also fire.
        """
        from PySide6.QtGui import QWheelEvent  # noqa: PLC0415

        if not isinstance(event, QWheelEvent):
            return False
        mods = event.modifiers()
        # Qt.KeyboardModifier on macOS uses MetaModifier for Cmd; on
        # Linux/Windows ControlModifier. Accept either as "Y-zoom".
        y_zoom = bool(
            mods & (Qt.KeyboardModifier.MetaModifier | Qt.KeyboardModifier.ControlModifier)
        )
        # Per-notch zoom factor — same shape pyqtgraph uses internally.
        delta = event.angleDelta().y()
        if delta == 0:
            return False
        factor = 1.0 / (1.001**delta)  # >1 zooms out, <1 zooms in
        vb = self.view_box
        # Center the zoom on the mouse position so the bar under the
        # cursor stays put — TradingView convention.
        scene_pos = event.position()
        view_pos = vb.mapSceneToView(self._plot_widget.mapToScene(scene_pos.toPoint()))
        if y_zoom:
            vb.scaleBy((1.0, factor), center=view_pos)
        else:
            vb.scaleBy((factor, 1.0), center=view_pos)
        return True

    def _handle_key(self, event: object) -> bool:
        """Arrow-key navigation: ±1 bar, Shift+arrow ±10 bars."""
        from PySide6.QtGui import QKeyEvent  # noqa: PLC0415

        if not isinstance(event, QKeyEvent):
            return False
        key = event.key()
        if key not in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            return False
        step = 10 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
        bar_spacing = (self._natural_body_width or 1.0) / 0.7
        dx = bar_spacing * step
        if key == Qt.Key.Key_Left:
            dx = -dx
        vb = self.view_box
        (xmin, xmax), _ = vb.viewRange()
        new_xmin = xmin + dx
        new_xmax = xmax + dx
        # Clamp to data bounds (with one-bar padding).
        pad = self._natural_body_width or 1.0
        if new_xmin < self._data_x_min - pad:
            shift = (self._data_x_min - pad) - new_xmin
            new_xmin += shift
            new_xmax += shift
        if new_xmax > self._data_x_max + pad:
            shift = (self._data_x_max + pad) - new_xmax
            new_xmin += shift
            new_xmax += shift
        vb.setXRange(new_xmin, new_xmax, padding=0.0)
        return True

    # ─── Trade-Replay Mode (Phase 5c Part 2) ─────────────────────────

    @property
    def trade_replay_active(self) -> bool:
        return self._trade_replay_active

    def enter_trade_replay_mode(self, trade: Trade) -> None:
        """Switch the pane into Trade-Replay-Mode.

        Adds horizontal SL/TP lines (initially hidden until the controller
        emits the first level) and entry/exit markers anchored to
        ``trade.entry.time / .price`` and ``trade.exit.time / .price``.
        MainWindow drives the levels via ``set_replay_sl_level`` and
        ``set_replay_tp_level`` as the controller advances. The view
        range stays whatever the caller pins via ``set_replay_view_range``
        (the chart's auto-scale is disabled for the duration so the
        forming-bar animation doesn't constantly jitter the X axis).
        """
        if self._trade_replay_active:
            return
        self._trade_replay_active = True
        # Stop pyqtgraph from auto-rescaling when set_data is called
        # with a growing set of candles — we want the view pinned to the
        # trade window so the forming bar grows visibly to the right.
        self._plot_item.disableAutoRange(axis="xy")
        # Hide the current-price tag — Trade-Replay-Mode is past tense.
        self._current_price.hide()

        sl_pen = pg.mkPen(QColor(colors.bearish), width=1, style=Qt.PenStyle.DashLine)
        tp_pen = pg.mkPen(QColor(colors.bullish), width=1, style=Qt.PenStyle.DashLine)
        self._sl_line = pg.InfiniteLine(angle=0, pen=sl_pen, movable=False)
        self._tp_line = pg.InfiniteLine(angle=0, pen=tp_pen, movable=False)
        self._sl_line.hide()
        self._tp_line.hide()
        self._plot_item.addItem(self._sl_line, ignoreBounds=True)
        self._plot_item.addItem(self._tp_line, ignoreBounds=True)

        entry_color = colors.bullish if trade.entry.side is OrderSide.BUY else colors.bearish
        entry_x = trade.entry.time.timestamp()
        exit_x = trade.exit.time.timestamp()
        # Entry marker: hollow triangle pointing in the entry direction.
        self._entry_marker = pg.ScatterPlotItem(
            x=[entry_x],
            y=[trade.entry.price],
            symbol="t1" if trade.entry.side is OrderSide.BUY else "t",
            size=16,
            pen=pg.mkPen(QColor(entry_color), width=2),
            brush=pg.mkBrush(QColor(colors.bg_primary)),
        )
        # Exit marker: solid X.
        exit_color = colors.bullish if trade.gross_pnl >= 0 else colors.bearish
        self._exit_marker = pg.ScatterPlotItem(
            x=[exit_x],
            y=[trade.exit.price],
            symbol="x",
            size=16,
            pen=pg.mkPen(QColor(exit_color), width=2),
            brush=pg.mkBrush(QColor(exit_color)),
        )
        self._plot_item.addItem(self._entry_marker, ignoreBounds=True)
        self._plot_item.addItem(self._exit_marker, ignoreBounds=True)

    def set_replay_view_range(
        self,
        *,
        x_min: datetime,
        x_max: datetime,
        y_min: float,
        y_max: float,
    ) -> None:
        """Pin the view to the trade window for the duration of replay.

        ``x_min`` / ``x_max`` are datetimes (converted to POSIX seconds to
        match the candle item's x coordinates); ``y_min`` / ``y_max`` get a
        small padding so SL/TP lines aren't flush against the borders.
        """
        if not self._trade_replay_active:
            return
        x0 = x_min.timestamp()
        x1 = x_max.timestamp()
        y_pad = max(0.5, (y_max - y_min) * 0.1)
        self._plot_item.setXRange(x0, x1, padding=0.02)
        self._plot_item.setYRange(y_min - y_pad, y_max + y_pad, padding=0.0)

    def exit_trade_replay_mode(self) -> None:
        """Tear down the Trade-Replay-Mode overlay items."""
        if not self._trade_replay_active:
            return
        self._trade_replay_active = False
        for item in (self._sl_line, self._tp_line, self._entry_marker, self._exit_marker):
            if item is not None:
                self._plot_item.removeItem(item)
        self._sl_line = None
        self._tp_line = None
        self._entry_marker = None
        self._exit_marker = None
        # Restore Y auto-range; X stays where the user-driven full-replay
        # view left it.
        self._plot_item.enableAutoRange(axis="y", enable=True)

    def set_replay_sl_level(self, price: float) -> None:
        """Move the SL horizontal line. No-op if not in Trade-Replay-Mode."""
        if self._sl_line is None:
            return
        self._sl_line.setPos(price)
        self._sl_line.show()

    def set_replay_tp_level(self, price: float) -> None:
        if self._tp_line is None:
            return
        self._tp_line.setPos(price)
        self._tp_line.show()

    def set_replay_candles(
        self,
        closed_higher_tf_bars: list[Bar],
        forming_bar: Bar | None,
    ) -> None:
        """Render the replay window: all closed higher-TF bars so far,
        plus the (in-progress) forming bar appended at the end.

        Unlike :meth:`set_data`, this does **not** reset the view range —
        the trade-replay caller pinned it once via
        :meth:`set_replay_view_range` so the forming bar grows visibly to
        the right without the view jittering on every tick.

        MVP choice per the Phase 5c Part 2 spec: full-replace each tick.
        For the typical window size (≤ a few hundred 1s bars → tens of
        higher-TF bars + 1 forming) this is well under one frame; the
        incremental-update Polish item is deferred until profiling
        actually flags it.
        """
        bars: list[Bar] = list(closed_higher_tf_bars)
        if forming_bar is not None:
            bars.append(forming_bar)
        if not bars:
            return
        # Build OHLCV arrays in the same shape `set_data` would.
        x = np.asarray(
            [b.time.timestamp() for b in bars],
            dtype=np.float64,
        )
        o = np.asarray([b.open for b in bars], dtype=np.float64)
        h = np.asarray([b.high for b in bars], dtype=np.float64)
        low_ = np.asarray([b.low for b in bars], dtype=np.float64)
        c = np.asarray([b.close for b in bars], dtype=np.float64)
        v = np.asarray(
            [b.volume if b.volume is not None else 0.0 for b in bars],
            dtype=np.float64,
        )
        times = [b.time for b in bars]
        self._candles.set_data(x, o, h, low_, c)
        self._crosshair.set_data(x, o, h, low_, c, v, times)
        self._hide_empty_state()

    # ─── internals ───────────────────────────────────────────────────

    def _show_empty_state(self, message: str) -> None:
        self._empty_label.setText(message)
        self._empty_label.adjustSize()
        self._reposition_empty_label()
        self._empty_label.show()
        self._empty_label.raise_()
        # Clear the plot so the user can't see stale data behind the label.
        empty = np.array([], dtype=np.float64)
        self._candles.set_data(empty, empty, empty, empty, empty)
        self._current_price.hide()

    def _hide_empty_state(self) -> None:
        self._empty_label.hide()

    def _reposition_empty_label(self) -> None:
        """Center the label inside the plot widget."""
        pw = self._plot_widget.size()
        lbl = self._empty_label.sizeHint()
        x = max(0, (pw.width() - lbl.width()) // 2)
        y = max(0, (pw.height() - lbl.height()) // 2)
        self._empty_label.move(x, y)

    def resizeEvent(self, event: object) -> None:  # noqa: N802 — Qt API
        # Re-center both overlays on every resize so they stay anchored
        # as the window grows/shrinks.
        if not self._empty_label.isHidden():
            self._reposition_empty_label()
        if not self._ohlc_label.isHidden():
            self._reposition_ohlc_label()
        super().resizeEvent(event)  # type: ignore[arg-type]

    def _on_hover(self, rec: OHLCRecord | None) -> None:
        if rec is None:
            self._ohlc_label.hide()
            return
        self._ohlc_label.setText(format_ohlc(rec))
        self._ohlc_label.adjustSize()
        self._reposition_ohlc_label()
        self._ohlc_label.show()
        self._ohlc_label.raise_()

    def _reposition_ohlc_label(self) -> None:
        """Pin the OHLC info box to the top-centre of the plot widget."""
        pw = self._plot_widget.size()
        lbl = self._ohlc_label.sizeHint()
        x = max(8, (pw.width() - lbl.width()) // 2)
        self._ohlc_label.move(x, 8)

    @staticmethod
    def _times_at(
        x_sub: NDArray[np.float64],
        *,
        times_full: list[datetime],
    ) -> list[datetime]:
        """Pick the parallel timestamps for downsampled x values via
        nearest-index match in the full timestamp array."""
        if not times_full:
            return []
        # Build the lookup array once.
        full_seconds = np.array(
            [t.timestamp() for t in times_full],
            dtype=np.float64,
        )
        out: list[datetime] = []
        for xs in x_sub:
            idx = int(np.argmin(np.abs(full_seconds - float(xs))))
            out.append(times_full[idx])
        return out
