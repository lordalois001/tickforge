"""Sub-pane for oscillator indicators (RSI, MACD, Stochastic, ADX, …).

The chart's main pane is locked to the price scale and would visually
collapse if we overlaid an RSI in there. This sub-pane sits below the
chart (mirror-linked X-axis) and renders one or more oscillator series
on its own scale, auto-ranged across all visible values per replay
tick.

**Scale coexistence.** Phase 5 hosts every sub-indicator on the same
Y-axis — that's a deliberate simplification. If a user has an RSI
(0..100) and a MACD (-0.5..0.5) active simultaneously, the MACD line
will appear nearly flat near zero. The fix is per-series Y-scaling
(twin Y axes or normalised display), which is itself a UX call worth a
proper design pass — left as a Phase-8 follow-up rather than half-
implemented here.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import QWidget

from tickforge.gui.theme import colors, style_plot_widget

__all__ = ["OscillatorPane"]


# Cycled per-line colours. Picked so each is visible against the dark
# background and distinct from the bullish/bearish/accent tokens that
# the chart and equity pane already use.
_LINE_PALETTE: tuple[str, ...] = (
    "#82AAFF",  # blue
    "#FFCB6B",  # amber
    "#C792EA",  # purple
    "#F78C6C",  # coral
    "#89DDFF",  # cyan
    "#E1F08B",  # lime
)


class OscillatorPane(pg.PlotWidget):  # type: ignore[misc]
    """Multi-line sub-pane for oscillators."""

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

        # Indicator id → (full_x array, full_y array, PlotDataItem).
        self._series: dict[str, tuple[np.ndarray, np.ndarray, pg.PlotDataItem]] = {}

    # ─── public API ──────────────────────────────────────────────────────

    def set_series(
        self,
        *,
        x_times: Sequence[datetime],
        series_by_id: dict[str, list[float | None]],
    ) -> None:
        """Replace the rendered series set.

        ``x_times`` is shared by every series (they're all aligned to
        the primary-timeframe bars). ``series_by_id`` maps each
        indicator's stable handle id to its values; ``None`` slots are
        rendered as NaN (pyqtgraph leaves those as gaps in the line).
        """
        # Clear any series that are gone.
        for handle_id in list(self._series):
            if handle_id not in series_by_id:
                _, _, item = self._series.pop(handle_id)
                self.removeItem(item)

        x_arr = (
            np.fromiter((t.timestamp() for t in x_times), dtype=np.float64, count=len(x_times))
            if x_times
            else np.array([], dtype=np.float64)
        )

        for i, (handle_id, values) in enumerate(series_by_id.items()):
            y_arr = np.array(
                [v if v is not None else np.nan for v in values],
                dtype=np.float64,
            )
            if handle_id not in self._series:
                colour = _LINE_PALETTE[i % len(_LINE_PALETTE)]
                line = pg.PlotDataItem(
                    pen=pg.mkPen(colour, width=1.2),
                    antialias=True,
                    connect="finite",  # break the line over NaN gaps
                )
                self.addItem(line)
                self._series[handle_id] = (x_arr, y_arr, line)
            else:
                _, _, line = self._series[handle_id]
                self._series[handle_id] = (x_arr, y_arr, line)

    def set_visible_idx(self, idx: int) -> None:
        """Render the first ``idx + 1`` samples of every loaded series."""
        if not self._series:
            return
        y_min, y_max = float("inf"), float("-inf")
        for x_arr, y_arr, line in self._series.values():
            if x_arr.size == 0:
                line.setData([], [])
                continue
            i = max(0, min(idx, x_arr.size - 1))
            x_slice = x_arr[: i + 1]
            y_slice = y_arr[: i + 1]
            line.setData(x_slice, y_slice)
            finite = y_slice[np.isfinite(y_slice)]
            if finite.size:
                y_min = min(y_min, float(finite.min()))
                y_max = max(y_max, float(finite.max()))

        if y_min < y_max:
            vb = self.getPlotItem().getViewBox()
            vb.setYRange(y_min, y_max, padding=0.10)
        elif y_min == y_max and y_min != float("inf"):
            vb = self.getPlotItem().getViewBox()
            vb.setYRange(y_min - 1.0, y_max + 1.0, padding=0)

    def clear_series(self) -> None:
        for _, _, item in self._series.values():
            self.removeItem(item)
        self._series.clear()

    @property
    def series_ids(self) -> list[str]:
        return list(self._series)
