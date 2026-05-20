"""Custom volume-bar item analogous to CandlestickItem.

`pg.BarGraphItem` ignores the per-bar `brushes` parameter in the
pyqtgraph version we ship (Phase 4 follow-up). We sidestep the issue
by rolling our own `pg.GraphicsObject` that uses the same QPicture-blit
strategy as `CandlestickItem`: build the picture once per set_data,
paint() blits.

Visual:
* Bullish (close >= open) bars use `colors.bullish` with alpha 0.4.
* Bearish bars use `colors.bearish` with alpha 0.4.
* Body width is the median bar gap * 0.7 — same heuristic as the
  candlestick item so volume bars sit centred under their candles.

Pure offline tests can drive this through `set_data()`; smoke tests
under `tests/unit/gui` instantiate, push synthetic OHLCV, and verify
the bounding rect grows.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from numpy.typing import NDArray
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPicture

from tradeview.gui.theme import colors

__all__ = ["BAR_ALPHA", "VolumeItem", "format_volume_compact"]


# 0.4 alpha — semi-transparent. Picked to read as a secondary visual
# layer below the candles even when chart and volume share a region.
BAR_ALPHA = 0.4


def _alpha_brush(hex_color: str, alpha: float) -> QBrush:
    qc = QColor(hex_color)
    qc.setAlphaF(alpha)
    return QBrush(qc)


def format_volume_compact(value: float) -> str:
    """Render `value` as a compact human-readable string.

    | range           | output |
    |-----------------|--------|
    | ≥ 1_000_000     | "1.2M" |
    | ≥ 1_000         | "47.5K" |
    | < 1_000         | "950"  |
    | None / NaN      | ""     |

    Used both by the volume-pane Y-axis (only two ticks: 0 and max)
    and by the crosshair OHLC info box so the user reads volume the
    same way regardless of where it shows up.
    """
    if not np.isfinite(value):
        return ""
    abs_v = abs(value)
    if abs_v >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if abs_v >= 1_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:.0f}"


class VolumeItem(pg.GraphicsObject):  # type: ignore[misc]
    """Renders volume bars from parallel x / open / close / volume
    arrays. Call `set_data(...)` once per data update."""

    def __init__(self, *, body_width_ratio: float = 0.7) -> None:
        super().__init__()
        if not 0 < body_width_ratio <= 1:
            raise ValueError(
                f"VolumeItem: body_width_ratio must be in (0, 1], got {body_width_ratio}"
            )
        self._ratio = body_width_ratio
        self._picture: QPicture = QPicture()
        self._bounds = QRectF()
        self._brush_bull = _alpha_brush(colors.bullish, BAR_ALPHA)
        self._brush_bear = _alpha_brush(colors.bearish, BAR_ALPHA)
        # No outline — the alpha fill is enough body for a volume bar
        # and a 1-pixel pen at hundreds of bars is busy noise.
        self._pen = QPen(Qt.PenStyle.NoPen)

    # ─── public API ──────────────────────────────────────────────────

    def set_data(
        self,
        x: NDArray[np.float64],
        open_: NDArray[np.float64],
        close: NDArray[np.float64],
        volume: NDArray[np.float64],
    ) -> None:
        n = x.shape[0]
        if not (open_.shape[0] == close.shape[0] == volume.shape[0] == n):
            raise ValueError("VolumeItem.set_data: array length mismatch")

        self._picture = QPicture()
        if n == 0:
            self._bounds = QRectF()
            self.update()
            self.informViewBoundsChanged()
            return

        width = self._estimate_width(x)
        half = width / 2.0
        max_v = float(volume.max()) if volume.size else 0.0
        painter = QPainter(self._picture)
        try:
            painter.setPen(self._pen)
            for i in range(n):
                xi = float(x[i])
                v = float(volume[i])
                if v <= 0:
                    continue
                if float(close[i]) >= float(open_[i]):
                    painter.setBrush(self._brush_bull)
                else:
                    painter.setBrush(self._brush_bear)
                painter.drawRect(QRectF(xi - half, 0.0, width, v))
        finally:
            painter.end()

        self._bounds = QRectF(
            float(x.min()) - half,
            0.0,
            float(x.max() - x.min()) + width,
            max_v,
        )
        self.update()
        self.informViewBoundsChanged()

    # ─── GraphicsObject overrides ────────────────────────────────────

    def paint(self, painter: QPainter, *_unused: object) -> None:
        painter.drawPicture(0, 0, self._picture)

    def boundingRect(self) -> QRectF:  # noqa: N802 — Qt API
        return self._bounds

    # ─── helpers ─────────────────────────────────────────────────────

    def _estimate_width(self, x: NDArray[np.float64]) -> float:
        if x.shape[0] < 2:
            return 1.0
        return float(np.median(np.diff(x))) * self._ratio


class CompactVolumeAxis(pg.AxisItem):  # type: ignore[misc]
    """Two-tick Y-axis ('0', 'max') with K/M-suffixed labels.

    Plain pg.AxisItem with `setTicks` would work for fixed data, but
    we need the labels to track whatever `VolumeItem` reports as its
    current upper bound — so we override `tickValues` and re-emit
    when `set_max(v)` is called externally.
    """

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._max: float = 0.0

    def set_max(self, value: float) -> None:
        self._max = max(0.0, float(value))
        self.picture = None  # force redraw
        self.update()

    def tickValues(  # noqa: N802 — Qt API
        self,
        minVal: float,  # noqa: N803 — Qt API
        maxVal: float,  # noqa: N803 — Qt API
        size: float,
    ) -> list[tuple[float, list[float]]]:
        # Two ticks only — 0 and max — at the major (largest-spacing)
        # level. The intermediate levels (returned as empty lists)
        # suppress sub-ticks.
        if self._max <= 0:
            return [(maxVal, [minVal, maxVal])]
        return [(self._max, [0.0, self._max])]

    def tickStrings(  # noqa: N802 — Qt API
        self, values: list[float], scale: float, spacing: float
    ) -> list[str]:
        return [format_volume_compact(float(v) * float(scale)) for v in values]
