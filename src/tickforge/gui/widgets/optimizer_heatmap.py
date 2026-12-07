"""2D heatmap / scatter for an optimizer's objective surface.

Visible only when the search space has exactly two Variable
parameters. For higher-dim spaces we hide the pane and show a short
hint -- "Heatmap needs exactly two variable parameters" -- so the
user understands why nothing's rendered. Multi-dim parameter
importance lives in the Optuna dashboard, not here.

Two rendering modes:

* **Grid sweep**: an :class:`pyqtgraph.ImageItem` over the grid of
  (param_x, param_y) cells, colored by objective. NaN cells (trial
  failed / inadmissible) stay transparent.
* **Random / Bayesian**: a :class:`pyqtgraph.ScatterPlotItem` with
  one dot per trial, colored by objective. The dots overlap nicely
  for clusters that the sampler has been drawn to.

Both modes share the same ColorMap (low -> dim, high -> bright
accent) so the visual reading is consistent across methods. The
specific color choice comes from theme tokens so the heatmap stays
in TickForge's identity.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QStackedLayout, QWidget

from tickforge.gui.theme import colors, style_plot_widget

if TYPE_CHECKING:
    from tickforge.optimization.trial import Trial

__all__ = ["OptimizerHeatmapPane"]


def _make_colormap() -> pg.ColorMap:
    """Build a 3-stop colormap from theme tokens.

    Low objective -> dim accent muted; mid -> accent primary; high ->
    accent bright. Keeps the heatmap in TickForge's identity without
    pulling in a third-party palette.
    """

    def _rgba(hex_str: str) -> tuple[int, int, int, int]:
        c = QColor(hex_str)
        return (c.red(), c.green(), c.blue(), c.alpha())

    stops = np.array([0.0, 0.5, 1.0])
    colours = np.array(
        [
            _rgba(colors.accent_muted),
            _rgba(colors.accent_primary),
            _rgba(colors.accent_bright),
        ],
        dtype=np.ubyte,
    )
    return pg.ColorMap(stops, colours)


class OptimizerHeatmapPane(QWidget):
    """Objective heatmap / scatter for two-variable parameter spaces.

    Public surface:
    * :meth:`set_trials(trials, param_names, *, mode)` -- render the
      data. ``mode`` is ``"grid"`` (heatmap) or ``"scatter"`` (random /
      bayesian).
    * :meth:`show_unavailable(reason)` -- swap to the hint label when
      the search space isn't 2D.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)

        # Page 0: the plot.
        self._plot = pg.PlotWidget()
        style_plot_widget(self._plot)
        self._plot.showGrid(x=True, y=True, alpha=0.1)
        self._plot.setLabel("bottom", "param x")
        self._plot.setLabel("left", "param y")
        self._stack.addWidget(self._plot)

        # Page 1: the unavailable hint.
        self._hint = QLabel("", self)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(f"color: {colors.text_secondary}; padding: 16px;")
        self._stack.addWidget(self._hint)

        # Image / scatter items get added on demand so we can reset
        # them across runs without leaking GraphicsObjects.
        self._image: pg.ImageItem | None = None
        self._scatter: pg.ScatterPlotItem | None = None
        self._cmap = _make_colormap()
        # Start in the unavailable state until somebody hands us data.
        self.show_unavailable("Heatmap needs exactly two variable parameters in the search space.")

    # ─── public ─────────────────────────────────────────────────────

    def show_unavailable(self, reason: str) -> None:
        """Hide the plot and show ``reason`` instead. Used both for the
        initial empty state and for >2D search spaces."""
        self._hint.setText(reason)
        self._stack.setCurrentIndex(1)

    def clear(self) -> None:
        """Drop any rendered items but keep the plot page visible."""
        if self._image is not None:
            self._plot.removeItem(self._image)
            self._image = None
        if self._scatter is not None:
            self._plot.removeItem(self._scatter)
            self._scatter = None

    def set_trials(
        self,
        trials: Sequence[Trial],
        param_names: tuple[str, str],
        *,
        mode: str,
    ) -> None:
        """Render ``trials`` on the pane.

        ``param_names`` is the (x, y) pair from the search space's
        ``param_order``; the second variable param is on the Y axis.
        ``mode`` is ``"grid"`` or ``"scatter"`` and selects the
        rendering. Unknown modes raise so the optimizer-tab catches
        the bug in tests rather than producing a silent blank pane.
        """
        if mode not in ("grid", "scatter"):
            raise ValueError(
                f"OptimizerHeatmapPane.set_trials: mode must be 'grid' or 'scatter', got {mode!r}"
            )
        self.clear()
        self._stack.setCurrentIndex(0)
        self._plot.setLabel("bottom", param_names[0])
        self._plot.setLabel("left", param_names[1])

        # Strip trials that don't carry an objective value (failed or
        # inadmissible). For the grid path the cell stays NaN/empty;
        # for scatter we simply don't plot the dot.
        usable = [
            t
            for t in trials
            if t.objective_value is not None
            and param_names[0] in t.params
            and param_names[1] in t.params
        ]
        if not usable:
            self.show_unavailable("No trials with finite objective yet.")
            return

        if mode == "grid":
            self._render_grid(usable, param_names)
        else:
            self._render_scatter(usable, param_names)

    # ─── renderers ─────────────────────────────────────────────────

    def _render_grid(
        self,
        trials: Sequence[Trial],
        param_names: tuple[str, str],
    ) -> None:
        """Build an image whose cells are objective values per (x, y).

        Cells with no trial stay NaN so the colormap renders them as
        transparent. The X / Y tick values come from the sorted unique
        param values across all trials.
        """
        xs_unique = sorted({t.params[param_names[0]] for t in trials})
        ys_unique = sorted({t.params[param_names[1]] for t in trials})
        if len(xs_unique) < 2 or len(ys_unique) < 2:
            # Single column / single row -- nothing to image. Fall back.
            self._render_scatter(trials, param_names)
            return
        x_index = {v: i for i, v in enumerate(xs_unique)}
        y_index = {v: i for i, v in enumerate(ys_unique)}
        grid = np.full((len(xs_unique), len(ys_unique)), np.nan, dtype=np.float64)
        for t in trials:
            i = x_index[t.params[param_names[0]]]
            j = y_index[t.params[param_names[1]]]
            # `objective_value` is float | None; we already filtered None.
            grid[i, j] = float(t.objective_value)  # type: ignore[arg-type]

        # Position the image so its lower-left corner sits at
        # (xs_unique[0], ys_unique[0]). pyqtgraph's ImageItem doesn't
        # do that by default; we apply a transform via setRect.
        self._image = pg.ImageItem(grid)
        self._image.setLookupTable(self._cmap.getLookupTable())
        # Map array indices to data coordinates: stretch so each cell
        # spans the gap between adjacent unique values. For evenly
        # spaced grids this matches the data; for uneven grids it
        # still produces something readable rather than overlapping.
        x_extent = xs_unique[-1] - xs_unique[0]
        y_extent = ys_unique[-1] - ys_unique[0]
        if x_extent == 0 or y_extent == 0:
            self._render_scatter(trials, param_names)
            return
        from PySide6.QtCore import QRectF  # noqa: PLC0415

        self._image.setRect(QRectF(xs_unique[0], ys_unique[0], x_extent, y_extent))
        self._plot.addItem(self._image)
        self._plot.setXRange(xs_unique[0], xs_unique[-1], padding=0.02)
        self._plot.setYRange(ys_unique[0], ys_unique[-1], padding=0.02)

    def _render_scatter(
        self,
        trials: Sequence[Trial],
        param_names: tuple[str, str],
    ) -> None:
        """Each trial is one dot, colored by objective.

        Used for Random / Bayesian (and as a fall-back when a Grid
        sweep has only one row or column). Objective normalisation
        stretches the colormap across the actual (min, max) so the
        contrast stays useful even if the range is tight.
        """
        xs = np.array([t.params[param_names[0]] for t in trials], dtype=np.float64)
        ys = np.array([t.params[param_names[1]] for t in trials], dtype=np.float64)
        # objective_value: float | None. We filter Nones in set_trials.
        objectives = np.array(
            [float(t.objective_value or 0.0) for t in trials],  # 0.0 unused — None filtered
            dtype=np.float64,
        )
        v_min = float(objectives.min())
        v_max = float(objectives.max())
        norm = (
            (objectives - v_min) / (v_max - v_min) if v_max > v_min else np.zeros_like(objectives)
        )
        lut = self._cmap.getLookupTable()
        # Map normalised values [0, 1] to LUT indices [0, len-1].
        indices = (norm * (len(lut) - 1)).astype(int)
        brushes = [pg.mkBrush(*lut[i]) for i in indices]

        self._scatter = pg.ScatterPlotItem(
            x=xs,
            y=ys,
            size=10,
            symbol="o",
            brush=brushes,
            pen=pg.mkPen(colors.bg_primary, width=1),
        )
        self._plot.addItem(self._scatter)
        # Pad the range slightly so dots near the edge aren't clipped.
        x_pad = (xs.max() - xs.min()) * 0.05 if xs.max() > xs.min() else 1.0
        y_pad = (ys.max() - ys.min()) * 0.05 if ys.max() > ys.min() else 1.0
        self._plot.setXRange(xs.min() - x_pad, xs.max() + x_pad, padding=0)
        self._plot.setYRange(ys.min() - y_pad, ys.max() + y_pad, padding=0)
