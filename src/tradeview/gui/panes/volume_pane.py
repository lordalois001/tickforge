"""Volume sub-pane.

Renders the volume bars on a PlotWidget whose X axis is mirror-linked
to the chart pane's ViewBox. The bars themselves come from a custom
`VolumeItem` (built around a QPicture for fast paint) which replaces
the Phase-4 `pg.BarGraphItem` — pyqtgraph silently ignored the per-bar
`brushes` argument in that release, so bullish/bearish colouring
didn't work.

The Y-axis on this pane uses a `CompactVolumeAxis` with only two
ticks (0 and the current max), labels rendered as compact K/M
strings (`47.5K`, `1.2M`). The chart-pane's right-side Y-axis is
echoed here, but volume's left axis stays hidden.
"""

from __future__ import annotations

import numpy as np
import polars as pl
import pyqtgraph as pg
from PySide6.QtWidgets import QWidget

from tradeview.gui.chart.volume_item import CompactVolumeAxis, VolumeItem
from tradeview.gui.theme import colors, style_plot_widget

__all__ = ["VolumePane"]


class VolumePane(pg.PlotWidget):  # type: ignore[misc]
    """A short PlotWidget that draws volume bars under the chart."""

    def __init__(self, link_view: pg.ViewBox | None = None, parent: QWidget | None = None) -> None:
        self._axis = CompactVolumeAxis(orientation="right")
        super().__init__(parent, axisItems={"right": self._axis})
        style_plot_widget(self)
        self.setMouseEnabled(x=False, y=False)
        # Bottom + left axes hidden — bottom is owned by the chart pane,
        # left would just be duplicating what the right axis shows.
        self.hideAxis("bottom")
        self.hideAxis("left")
        self.showAxis("right")
        right_axis = self.getPlotItem().getAxis("right")
        if right_axis is not None:
            right_axis.setPen(colors.border_subtle)
            right_axis.setTextPen(colors.text_secondary)
        self.showGrid(x=False, y=False)
        self._bars = VolumeItem()
        self.addItem(self._bars)
        vb = self.getPlotItem().getViewBox()
        vb.enableAutoRange(axis="y", enable=False)
        if link_view is not None:
            vb.setXLink(link_view)

    def set_data(self, df: pl.DataFrame) -> None:
        if df.height == 0 or "volume" not in df.columns:
            empty = np.array([], dtype=np.float64)
            self._bars.set_data(empty, empty, empty, empty)
            self._axis.set_max(0.0)
            return
        x = np.asarray(df["time"].dt.timestamp("ms").to_numpy() / 1000.0, dtype=np.float64)
        opens = np.asarray(df["open"].to_numpy(), dtype=np.float64)
        closes = np.asarray(df["close"].to_numpy(), dtype=np.float64)
        vols = np.asarray(df["volume"].fill_null(0.0).to_numpy(), dtype=np.float64)
        self._bars.set_data(x, opens, closes, vols)
        max_v = float(vols.max()) if vols.size else 0.0
        if max_v > 0:
            vb = self.getPlotItem().getViewBox()
            vb.setYRange(0.0, max_v * 1.05, padding=0)
            self._axis.set_max(max_v)
