"""Custom candlestick graphics item for pyqtgraph.

pyqtgraph ships no built-in candlestick — every TradingView clone in
the wild rolls its own. Ours follows the pyqtgraph documentation's
recommended pattern: subclass `pg.GraphicsObject`, pre-render the
candles into a `QPicture`, then blit it from `paint()`. That's the
fastest path because the heavy work happens once per `set_data()`
rather than once per repaint.

The body width is recomputable independent of the OHLC data via
:meth:`set_body_width` — the chart pane uses that to keep candle bodies
visible (≥ 2 screen pixels) at any zoom level. Without this, an extreme
zoom-out collapses every body to sub-pixel widths and the chart looks
like a tangled mess of overlapping wicks.

Theme colors come from `tradeview.gui.theme` exclusively — never a
literal hex string. Bullish (close >= open) uses `colors.bullish`,
bearish uses `colors.bearish`. The wick is the same colour as the
body so the chart still reads as "green vs red" at a glance even with
very small bodies.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from numpy.typing import NDArray
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPicture

from tradeview.gui.theme import colors

__all__ = ["CandlestickItem"]


class CandlestickItem(pg.GraphicsObject):  # type: ignore[misc]
    """Renders OHLC candles. Call `set_data(x, o, h, l, c)` once per
    data update — the geometry is cached as a `QPicture` until the next
    call. `set_body_width(width)` re-renders with a different body
    width without re-supplying the OHLC arrays.

    `x` is the time-axis position of each candle, in seconds-since-epoch
    (float). The default body width is the median gap between consecutive
    `x` values multiplied by ``body_width_ratio``.
    """

    def __init__(self, *, body_width_ratio: float = 0.7) -> None:
        super().__init__()
        if not 0 < body_width_ratio <= 1:
            raise ValueError(
                f"CandlestickItem: body_width_ratio must be in (0, 1], got {body_width_ratio}"
            )
        self._ratio = body_width_ratio
        self._picture: QPicture = QPicture()
        self._bounds = QRectF()
        # Pre-build brushes / pens so paint() doesn't allocate.
        # Pens are **cosmetic** (1 screen pixel regardless of zoom). Without
        # this the wick + body-outline pen widths get scaled by the view
        # transform — a 1.0-data-unit-wide line at typical M5 zooms is
        # ~0.07 screen pixels, i.e. invisible. The reference TradingView
        # look requires hairline wicks at every zoom level.
        self._brush_bull = QBrush(QColor(colors.bullish))
        self._brush_bear = QBrush(QColor(colors.bearish))
        self._pen_bull = QPen(QColor(colors.bullish))
        self._pen_bear = QPen(QColor(colors.bearish))
        self._pen_bull.setWidthF(1.0)
        self._pen_bear.setWidthF(1.0)
        self._pen_bull.setCosmetic(True)
        self._pen_bear.setCosmetic(True)
        # Cached arrays for re-render under a new body width.
        self._x: NDArray[np.float64] = np.empty(0, dtype=np.float64)
        self._o: NDArray[np.float64] = np.empty(0, dtype=np.float64)
        self._h: NDArray[np.float64] = np.empty(0, dtype=np.float64)
        self._l: NDArray[np.float64] = np.empty(0, dtype=np.float64)
        self._c: NDArray[np.float64] = np.empty(0, dtype=np.float64)
        self._current_width: float = 0.0

    # ─── public API ──────────────────────────────────────────────────

    def set_data(
        self,
        x: NDArray[np.float64],
        open_: NDArray[np.float64],
        high: NDArray[np.float64],
        low: NDArray[np.float64],
        close: NDArray[np.float64],
    ) -> None:
        """Replace the rendered candles with the given OHLC arrays.

        All five arrays must have the same length. An empty input
        clears the item — `paint()` then draws nothing.
        """
        n = x.shape[0]
        if not (open_.shape[0] == high.shape[0] == low.shape[0] == close.shape[0] == n):
            raise ValueError("CandlestickItem.set_data: array length mismatch")

        self._x = x
        self._o = open_
        self._h = high
        self._l = low
        self._c = close
        if n == 0:
            self._picture = QPicture()
            self._bounds = QRectF()
            self._current_width = 0.0
            self.update()
            self.informViewBoundsChanged()
            return
        self._render(self._candle_width(x))

    def set_body_width(self, width: float) -> None:
        """Re-render the cached candles with a different body width.

        Used by ``ChartPane`` to enforce a minimum screen-pixel width
        when zoomed far out. Callers pass *data-unit* widths (seconds
        on the chart's X axis); the chart pane handles the screen-
        pixel ↔ data-unit conversion via ``viewPixelSize``.
        """
        if self._x.shape[0] == 0 or width <= 0:
            return
        if abs(width - self._current_width) < 1e-9:
            return  # no-op
        self._render(width)

    def current_body_width(self) -> float:
        """Width of each candle body in data units (seconds)."""
        return self._current_width

    # ─── GraphicsObject overrides ────────────────────────────────────

    def paint(self, painter: QPainter, *_unused: object) -> None:
        painter.drawPicture(0, 0, self._picture)

    def boundingRect(self) -> QRectF:  # noqa: N802 — Qt API
        return self._bounds

    # ─── helpers ─────────────────────────────────────────────────────

    def _candle_width(self, x: NDArray[np.float64]) -> float:
        """Estimate the body width from the median gap between bars."""
        if x.shape[0] < 2:
            # Single bar: pick a sensible default that's visible on a
            # default ViewBox. The chart pane will set its X range
            # explicitly anyway.
            return 1.0
        diffs = np.diff(x)
        return float(np.median(diffs)) * self._ratio

    def _render(self, width: float) -> None:
        """Build the QPicture from the cached arrays + the given width."""
        n = self._x.shape[0]
        half = width / 2.0
        self._current_width = width
        self._picture = QPicture()
        painter = QPainter(self._picture)
        try:
            for i in range(n):
                xi = float(self._x[i])
                o = float(self._o[i])
                c = float(self._c[i])
                h = float(self._h[i])
                low_v = float(self._l[i])
                if c >= o:
                    painter.setPen(self._pen_bull)
                    painter.setBrush(self._brush_bull)
                else:
                    painter.setPen(self._pen_bear)
                    painter.setBrush(self._brush_bear)
                painter.drawLine(QPointF(xi, low_v), QPointF(xi, h))
                body_top = max(o, c)
                body_bottom = min(o, c)
                if body_top == body_bottom:
                    # Doji: open == close. A zero-height rect is
                    # invisible; draw a 1-screen-pixel horizontal line
                    # at the doji price instead. The cosmetic pen keeps
                    # it visible at any zoom.
                    painter.drawLine(
                        QPointF(xi - half, body_top),
                        QPointF(xi + half, body_top),
                    )
                else:
                    painter.drawRect(QRectF(xi - half, body_bottom, width, body_top - body_bottom))
        finally:
            painter.end()

        self._bounds = QRectF(
            float(self._x.min()) - half,
            float(self._l.min()),
            float(self._x.max() - self._x.min()) + width,
            float(self._h.max() - self._l.min()),
        )
        self.update()
        self.informViewBoundsChanged()
