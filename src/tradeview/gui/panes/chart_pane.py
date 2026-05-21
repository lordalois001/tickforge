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

from tradeview.gui.chart.candlestick_item import CandlestickItem
from tradeview.gui.chart.crosshair import Crosshair, OHLCRecord, format_ohlc
from tradeview.gui.chart.datetime_axis import DateTimeAxisItem
from tradeview.gui.chart.downsample import lttb
from tradeview.gui.theme import colors, fonts, style_plot_widget

__all__ = ["DOWNSAMPLE_THRESHOLD", "ChartPane"]


DOWNSAMPLE_THRESHOLD = 10_000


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

    def set_data(self, df: pl.DataFrame) -> None:
        """Render `df` (BAR_SCHEMA Polars frame). Empty df → empty state."""
        if df.height == 0:
            self._show_empty_state("No bars to display.")
            return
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
        # Reset Y-axis to the data range (X stays user-controlled).
        self._plot_item.enableAutoRange(axis="y", enable=True)
        self._plot_item.setXRange(float(x.min()), float(x.max()), padding=0.02)
        # Current-price tag at the last close.
        last_x = float(x[-1])
        last_c = float(c[-1])
        self._current_price.setText(f" {last_c:.2f} ")
        self._current_price.setPos(last_x, last_c)
        self._current_price.show()
        self._hide_empty_state()

    def set_empty_state(self, message: str) -> None:
        """Explicit empty state — called by the main window when a load
        succeeded but returned zero rows."""
        self._show_empty_state(message)

    def auto_scale(self) -> None:
        """Reset both axes to the data range. Bound to the chart's
        context-menu "Auto-Scale" action and to the host's button."""
        self._plot_item.enableAutoRange(axis="xy", enable=True)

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
