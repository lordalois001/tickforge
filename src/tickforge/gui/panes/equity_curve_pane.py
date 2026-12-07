"""Equity-curve sub-pane shown under the chart during replay.

A short ``PlotWidget`` whose X-axis is mirror-linked to the chart's
view-box (same as :class:`VolumePane`) so a pan/zoom on the chart
moves the equity-curve in lock-step. We don't auto-range Y by default;
on every replay tick the pane recomputes its own (min, max) over the
*visible* slice — without that, the very first bar's equity sample
would peg both ends of the axis to the initial cash value and the
curve would just be a flat line lost at the top of the pane.

Phase 5 ships a single line. Adding a drawdown-shading fill, marker
dots at trade exits, or a separate "balance vs equity" series would
all be straightforward extensions — none of them belong in the
introductory ship.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import QWidget

from tickforge.gui.theme import colors, style_plot_widget

__all__ = ["EquityCurvePane"]


class EquityCurvePane(pg.PlotWidget):  # type: ignore[misc]
    """Renders the equity-vs-time curve as a single line.

    Lifecycle::

        pane.set_full_curve(times, values)   # once after run finishes
        pane.set_visible_idx(N)              # every replay tick

    The full curve is loaded once; visibility cursor decides how much
    of it to draw. This keeps every replay-tick redraw O(1) — we don't
    re-allocate arrays per frame.
    """

    def __init__(self, link_view: pg.ViewBox | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        style_plot_widget(self)
        self.setMouseEnabled(x=False, y=False)
        self.hideAxis("bottom")
        self.hideAxis("left")
        self.showAxis("right")
        right_axis = self.getPlotItem().getAxis("right")
        if right_axis is not None:
            right_axis.setPen(colors.border_subtle)
            right_axis.setTextPen(colors.text_secondary)
        self.showGrid(x=False, y=True, alpha=0.06)

        vb = self.getPlotItem().getViewBox()
        vb.enableAutoRange(axis="y", enable=False)
        if link_view is not None:
            vb.setXLink(link_view)

        self._line = pg.PlotDataItem(
            pen=pg.mkPen(colors.accent_primary, width=1.5),
            antialias=True,
        )
        self.addItem(self._line)

        self._x: np.ndarray = np.array([], dtype=np.float64)
        self._y: np.ndarray = np.array([], dtype=np.float64)

    # ─── public API ──────────────────────────────────────────────────────

    def set_full_curve(
        self,
        times: Sequence[datetime],
        values: Sequence[float],
    ) -> None:
        """Bind the complete equity curve. Subsequent ``set_visible_idx``
        calls slice into this without re-reading from polars."""
        if len(times) != len(values):
            raise ValueError("EquityCurvePane: times and values length mismatch")
        if not times:
            self._x = np.array([], dtype=np.float64)
            self._y = np.array([], dtype=np.float64)
            self._line.setData([], [])
            return
        self._x = np.fromiter((t.timestamp() for t in times), dtype=np.float64, count=len(times))
        self._y = np.asarray(values, dtype=np.float64)

    def set_visible_idx(self, idx: int) -> None:
        """Render the first ``idx + 1`` samples of the loaded curve.

        ``idx`` is bounded; values outside ``[0, len-1]`` clamp at the
        edges so the replay can pass a primary-bar index directly even
        though the curve is sampled per-second.
        """
        if self._x.size == 0:
            self._line.setData([], [])
            return
        i = max(0, min(idx, self._x.size - 1))
        x_slice = self._x[: i + 1]
        y_slice = self._y[: i + 1]
        self._line.setData(x_slice, y_slice)

        if y_slice.size:
            lo = float(y_slice.min())
            hi = float(y_slice.max())
            if lo == hi:
                # Flat — give the axis a millimetre of slack so the line
                # doesn't render at the very top edge.
                lo -= 1.0
                hi += 1.0
            vb = self.getPlotItem().getViewBox()
            vb.setYRange(lo, hi, padding=0.05)

    def clear_curve(self) -> None:
        self._x = np.array([], dtype=np.float64)
        self._y = np.array([], dtype=np.float64)
        self._line.setData([], [])

    @property
    def total_points(self) -> int:
        return self._x.size
