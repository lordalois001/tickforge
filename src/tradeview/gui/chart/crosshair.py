"""Crosshair for the chart pane.

Two `InfiniteLine` items (one horizontal, one vertical) tracked to the
mouse position via the parent `PlotItem`'s `scene().sigMouseMoved`
signal. The X-axis line gets the timestamp label, the Y-axis line gets
the price label, and a four-line OHLC overlay sits in a corner showing
the bar under the cursor.

Colours: `colors.accent_primary` with `alpha=0.5` for the lines and
`bg_elevated` for the OHLC overlay background. Both come from
`tradeview.gui.theme` — no hex literals anywhere in this module.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import numpy as np
import pyqtgraph as pg
from numpy.typing import NDArray
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor

from tradeview.gui.chart.volume_item import format_volume_compact
from tradeview.gui.theme import colors

__all__ = ["Crosshair", "OHLCRecord"]


class OHLCRecord:
    """The bar under the crosshair. Lightweight container used by
    `Crosshair.on_hover` so consumers (a status-bar label, an info
    overlay) can format the values themselves."""

    __slots__ = ("close", "high", "low", "open", "time", "volume", "x")

    def __init__(
        self,
        *,
        x: float,
        time: datetime,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float | None,
    ) -> None:
        self.x = x
        self.time = time
        self.open = open_
        self.high = high
        self.low = low
        self.close = close
        self.volume = volume


def _make_pen(color_hex: str, *, alpha: float, width: float = 1.0) -> pg.mkPen:
    """Thin dashed accent pen for the crosshair lines.

    1px width, dashed, alpha 0.6 — reads as a guide rather than a
    feature. Cosmetic=True keeps the pen 1px on all DPRs.
    """
    qc = QColor(color_hex)
    qc.setAlphaF(alpha)
    pen = pg.mkPen(qc, width=width)
    pen.setStyle(Qt.PenStyle.DashLine)
    pen.setCosmetic(True)
    return pen


class Crosshair:
    """Attaches a crosshair to a `pg.PlotItem`. The crosshair tracks
    the mouse, snaps the X-line to the nearest bar centre, and
    publishes the bar under the cursor via the `on_hover` callback.

    Usage:
        crosshair = Crosshair(plot_item)
        crosshair.set_data(x, open_, high, low, close, volume, times)
        crosshair.on_hover = lambda rec: status_label.setText(rec.close)
    """

    def __init__(self, plot: pg.PlotItem) -> None:
        self._plot = plot
        accent = colors.accent_primary
        self._vline = pg.InfiniteLine(angle=90, movable=False, pen=_make_pen(accent, alpha=0.6))
        self._hline = pg.InfiniteLine(angle=0, movable=False, pen=_make_pen(accent, alpha=0.6))
        # The crosshair lines should not contribute to autoRange computation
        # (otherwise the Y-axis snaps to the cursor line's position).
        self._vline.setZValue(10)
        self._hline.setZValue(10)
        plot.addItem(self._vline, ignoreBounds=True)
        plot.addItem(self._hline, ignoreBounds=True)
        self._x: NDArray[np.float64] = np.array([], dtype=float)
        self._open: NDArray[np.float64] = np.array([], dtype=float)
        self._high: NDArray[np.float64] = np.array([], dtype=float)
        self._low: NDArray[np.float64] = np.array([], dtype=float)
        self._close: NDArray[np.float64] = np.array([], dtype=float)
        self._volume: NDArray[np.float64] | None = None
        self._times: list[datetime] = []
        self.on_hover: Callable[[OHLCRecord | None], None] | None = None
        # Hook the scene mouse-move signal. pyqtgraph emits a QPointF in
        # *scene* coordinates; we translate to view coords inside the
        # handler.
        scene = plot.scene()
        if scene is not None:
            scene.sigMouseMoved.connect(self._on_mouse_moved)

    def set_data(
        self,
        x: NDArray[np.float64],
        open_: NDArray[np.float64],
        high: NDArray[np.float64],
        low: NDArray[np.float64],
        close: NDArray[np.float64],
        volume: NDArray[np.float64] | None,
        times: list[datetime],
    ) -> None:
        n = x.shape[0]
        if not (open_.shape[0] == high.shape[0] == low.shape[0] == close.shape[0] == n):
            raise ValueError("Crosshair.set_data: array length mismatch")
        if len(times) != n:
            raise ValueError(f"Crosshair.set_data: times length {len(times)} != x length {n}")
        self._x = x.astype(np.float64, copy=False)
        self._open = open_.astype(np.float64, copy=False)
        self._high = high.astype(np.float64, copy=False)
        self._low = low.astype(np.float64, copy=False)
        self._close = close.astype(np.float64, copy=False)
        self._volume = volume.astype(np.float64, copy=False) if volume is not None else None
        self._times = times

    def snap_index(self, x_value: float) -> int | None:
        """Return the index of the bar whose `x` is closest to `x_value`,
        or `None` if no data is loaded. Pure helper used both by the
        mouse handler and by tests."""
        if self._x.shape[0] == 0:
            return None
        return int(np.argmin(np.abs(self._x - x_value)))

    # ─── internals ───────────────────────────────────────────────────

    def _on_mouse_moved(self, scene_pos: QPointF) -> None:
        vb = self._plot.getViewBox()
        if vb is None or not vb.sceneBoundingRect().contains(scene_pos):
            self._hline.hide()
            self._vline.hide()
            if self.on_hover is not None:
                self.on_hover(None)
            return
        view_pos = vb.mapSceneToView(scene_pos)
        idx = self.snap_index(view_pos.x())
        if idx is None:
            return
        x_snap = float(self._x[idx])
        self._vline.show()
        self._hline.show()
        self._vline.setPos(x_snap)
        self._hline.setPos(view_pos.y())
        if self.on_hover is not None:
            rec = OHLCRecord(
                x=x_snap,
                time=self._times[idx],
                open_=float(self._open[idx]),
                high=float(self._high[idx]),
                low=float(self._low[idx]),
                close=float(self._close[idx]),
                volume=(float(self._volume[idx]) if self._volume is not None else None),
            )
            self.on_hover(rec)


def format_ohlc(record: OHLCRecord) -> str:
    """Single-line OHLC[V] string for the info overlay.

    Tighter than Phase 4: no leading whitespace, two-space separator,
    volume routed through `format_volume_compact` ("47.5K", "1.2M")
    so it matches the volume-pane axis labels.

    Returns the string so this stays test-friendly without Qt; the
    host QLabel applies the mono font and rounded-border style.
    """
    ts = record.time.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    parts = [
        ts,
        f"O {record.open:.2f}",
        f"H {record.high:.2f}",
        f"L {record.low:.2f}",
        f"C {record.close:.2f}",
    ]
    if record.volume is not None:
        parts.append(f"V {format_volume_compact(record.volume)}")
    return "  ".join(parts)
