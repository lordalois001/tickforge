"""Volume sub-pane.

A short PlotWidget under the main chart that draws one vertical bar
per OHLC candle, coloured bullish/bearish like the candle body. The
X-axis is mirror-linked to the chart pane's `ViewBox` so pan/zoom
stays synchronised without explicit relay code.
"""

from __future__ import annotations

import numpy as np
import polars as pl
import pyqtgraph as pg
from numpy.typing import NDArray
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QWidget

from tradeview.gui.theme import colors, style_plot_widget

__all__ = ["VolumePane"]


class _VolumeBars(pg.BarGraphItem):  # type: ignore[misc]
    """Volume bars; rebuilt each call to `set_data`."""

    def __init__(self) -> None:
        super().__init__(x=[], height=[], width=1.0)


class VolumePane(pg.PlotWidget):  # type: ignore[misc]
    """A PlotWidget that draws volume bars and mirrors its X-axis to
    the supplied ViewBox.

    The chart-pane viewbox is passed at construction time so the link
    is set up exactly once. Caller responsibility: keep the chart and
    volume panes in a `QSplitter` so the user can resize the volume
    pane's height.
    """

    def __init__(self, link_view: pg.ViewBox | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        style_plot_widget(self)
        self.setMouseEnabled(x=False, y=False)
        self.hideAxis("bottom")  # bottom axis lives on the candle chart
        self._bars = _VolumeBars()
        self.addItem(self._bars)
        vb = self.getPlotItem().getViewBox()
        # Disable Y auto-range up front so the initial show() doesn't
        # snap Y back to the default (-0.5, 0.5) range when the bar
        # graph reports no bounds.
        vb.enableAutoRange(axis="y", enable=False)
        if link_view is not None:
            vb.setXLink(link_view)

    def set_data(self, df: pl.DataFrame) -> None:
        if df.height == 0 or "volume" not in df.columns:
            self._bars.setOpts(x=[], height=[])
            return
        x = np.asarray(df["time"].dt.timestamp("ms").to_numpy() / 1000.0, dtype=np.float64)
        opens = np.asarray(df["open"].to_numpy(), dtype=np.float64)
        closes = np.asarray(df["close"].to_numpy(), dtype=np.float64)
        vols = np.asarray(df["volume"].fill_null(0.0).to_numpy(), dtype=np.float64)
        brushes = _brushes_for(opens, closes)
        width = self._estimate_width(x)
        self._bars.setOpts(x=x, height=vols, width=width, brushes=brushes)
        # Y range hugs the data — BarGraphItem doesn't always propagate
        # bounds to the auto-range machinery so we set Y explicitly.
        max_v = float(vols.max()) if vols.size else 1.0
        if max_v > 0:
            vb = self.getPlotItem().getViewBox()
            vb.enableAutoRange(axis="y", enable=False)
            vb.setYRange(0.0, max_v * 1.05, padding=0)

    @staticmethod
    def _estimate_width(x: NDArray[np.float64]) -> float:
        if x.shape[0] < 2:
            return 1.0
        return float(np.median(np.diff(x))) * 0.7


def _brushes_for(opens: NDArray[np.float64], closes: NDArray[np.float64]) -> list[QBrush]:
    """Per-bar brush: bullish when close ≥ open, else bearish."""
    bull = QBrush(QColor(colors.bullish))
    bear = QBrush(QColor(colors.bearish))
    return [bull if c >= o else bear for o, c in zip(opens, closes, strict=True)]
