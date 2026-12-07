"""Tests for `OptimizerHeatmapPane`.

The pane has two modes ("grid" / "scatter") plus an unavailable state.
We assert each transition independently rather than rendering pixels,
which would be brittle across pyqtgraph versions.
"""

from __future__ import annotations

import pyqtgraph as pg
import pytest
from PySide6.QtWidgets import QApplication

from tickforge.gui.widgets.optimizer_heatmap import OptimizerHeatmapPane
from tickforge.optimization.trial import Trial


def _trial(num: int, x: int, y: int, value: float | None) -> Trial:
    return Trial(
        trial_number=num,
        params={"fast": x, "slow": y},
        cache_key=f"key-{num}",
        status="completed" if value is not None else "failed",
        objective_value=value,
    )


def test_initial_state_shows_hint_label(qapp: QApplication) -> None:
    pane = OptimizerHeatmapPane()
    # Index 1 is the hint page.
    assert pane._stack.currentIndex() == 1


def test_show_unavailable_swaps_to_hint(qapp: QApplication) -> None:
    pane = OptimizerHeatmapPane()
    pane.show_unavailable("custom reason")
    assert pane._stack.currentIndex() == 1
    assert pane._hint.text() == "custom reason"


def test_grid_mode_adds_image_item(qapp: QApplication) -> None:
    pane = OptimizerHeatmapPane()
    trials = [
        _trial(0, 5, 10, 1.0),
        _trial(1, 5, 20, 1.5),
        _trial(2, 10, 10, 2.0),
        _trial(3, 10, 20, 2.5),
    ]
    pane.set_trials(trials, ("fast", "slow"), mode="grid")
    assert pane._stack.currentIndex() == 0
    assert pane._image is not None
    assert pane._scatter is None


def test_scatter_mode_adds_scatter_item(qapp: QApplication) -> None:
    pane = OptimizerHeatmapPane()
    trials = [
        _trial(0, 5, 10, 1.0),
        _trial(1, 7, 15, 1.5),
        _trial(2, 9, 12, 2.0),
    ]
    pane.set_trials(trials, ("fast", "slow"), mode="scatter")
    assert pane._stack.currentIndex() == 0
    assert pane._scatter is not None
    assert pane._image is None


def test_grid_with_single_column_falls_back_to_scatter(qapp: QApplication) -> None:
    """A degenerate grid (all trials share the same X) can't be
    rendered as an image -- we fall back to scatter so the user still
    sees something."""
    pane = OptimizerHeatmapPane()
    trials = [
        _trial(0, 5, 10, 1.0),
        _trial(1, 5, 20, 1.5),
        _trial(2, 5, 30, 2.0),
    ]
    pane.set_trials(trials, ("fast", "slow"), mode="grid")
    assert pane._image is None
    assert pane._scatter is not None


def test_no_finite_objectives_shows_hint(qapp: QApplication) -> None:
    """All-None trials must show the empty hint, not crash."""
    pane = OptimizerHeatmapPane()
    trials = [_trial(0, 5, 10, None), _trial(1, 10, 15, None)]
    pane.set_trials(trials, ("fast", "slow"), mode="grid")
    assert pane._stack.currentIndex() == 1


def test_unknown_mode_raises(qapp: QApplication) -> None:
    pane = OptimizerHeatmapPane()
    with pytest.raises(ValueError, match="mode"):
        pane.set_trials([], ("fast", "slow"), mode="lol")


def test_set_trials_twice_does_not_leak_items(qapp: QApplication) -> None:
    """Re-rendering must remove the previous item before adding a new
    one so the plot doesn't accumulate ghosts across runs."""
    pane = OptimizerHeatmapPane()
    pane.set_trials(
        [_trial(0, 5, 10, 1.0), _trial(1, 10, 20, 2.0)],
        ("fast", "slow"),
        mode="scatter",
    )
    pane.set_trials(
        [_trial(0, 5, 10, 3.0), _trial(1, 10, 20, 4.0)],
        ("fast", "slow"),
        mode="scatter",
    )
    # Exactly one ScatterPlotItem should be on the plot.
    items = [
        item for item in pane._plot.getPlotItem().items if isinstance(item, pg.ScatterPlotItem)
    ]
    assert len(items) == 1
