"""Tests for `tradeview.gui.widgets.range_editor.RangeEditor`.

Mirror of ``test_parameter_editor`` but checking the optimizer-side
generation: each `Param` descriptor becomes a row with the right
range-input widgets, ``build_search_space()`` materialises the user's
edits, and the Variable checkbox pins individual params out of the
sweep without breaking the SearchSpace constructor.
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QListWidget, QSpinBox

from tradeview.gui.widgets.range_editor import RangeEditor
from tradeview.optimization.params import CategoricalParam, FloatParam, IntParam
from tradeview.optimization.search_space import (
    CategoricalChoices,
    FloatRange,
    IntRange,
)
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


class _AllThreeParams(Strategy):
    version = "0.1.0"
    fast = IntParam(default=20, low=2, high=200, step=1)
    slope = FloatParam(default=0.5, low=0.0, high=1.0, step=0.05)
    mode = CategoricalParam(default="both", choices=["long_only", "short_only", "both"])

    def on_bar(self, ctx: StrategyContext, bar: Any) -> None:  # pragma: no cover
        pass


class _NoParams(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Any) -> None:  # pragma: no cover
        pass


class _LogFloat(Strategy):
    version = "0.1.0"
    lr = FloatParam(default=0.001, low=1e-5, high=1.0, step=None, log=True)

    def on_bar(self, ctx: StrategyContext, bar: Any) -> None:  # pragma: no cover
        pass


# ─── construction ──────────────────────────────────────────────────────────


def test_empty_state_shows_hint_when_no_strategy(qapp: QApplication) -> None:
    editor = RangeEditor()
    # No rows yet, just the hint label.
    assert editor.variable_param_names() == []


def test_set_strategy_builds_one_row_per_param(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    assert set(editor._rows) == {"fast", "slope", "mode"}


def test_set_strategy_none_clears_rows(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    editor.set_strategy(None)
    assert editor._rows == {}


def test_set_strategy_with_no_params_shows_hint(qapp: QApplication) -> None:
    """A strategy with zero declared params must show a hint, not crash.
    Even though the optimizer wouldn't be useful here, the UI must
    degrade gracefully so the user can pick a different strategy."""
    editor = RangeEditor()
    editor.set_strategy(_NoParams)
    assert editor._rows == {}


# ─── int row ───────────────────────────────────────────────────────────────


def test_int_row_seeds_low_high_step_from_descriptor(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["fast"]
    # Three QSpinBoxes for low/high/step.
    spinboxes = row.findChildren(QSpinBox)
    assert len(spinboxes) == 3
    low, high, step = spinboxes
    assert low.value() == 2
    assert high.value() == 200
    assert step.value() == 1


def test_int_row_range_spec_reflects_edits(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["fast"]
    row._int_low.setValue(10)
    row._int_high.setValue(50)
    row._int_step.setValue(5)
    rng = row.range_spec()
    assert isinstance(rng, IntRange)
    assert rng.low == 10
    assert rng.high == 50
    assert rng.step == 5


# ─── float row ─────────────────────────────────────────────────────────────


def test_float_row_seeds_low_high_step_and_decimals(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["slope"]
    # QDoubleSpinBoxes for low/high/step.
    boxes = row.findChildren(QDoubleSpinBox)
    assert len(boxes) == 3
    low, high, step = boxes
    assert low.value() == pytest.approx(0.0)
    assert high.value() == pytest.approx(1.0)
    assert step.value() == pytest.approx(0.05)
    # step 0.05 → decimals enough to show two fractional digits.
    assert low.decimals() >= 2


def test_float_row_continuous_when_step_unchecked(qapp: QApplication) -> None:
    """FloatRange(step=None) is the continuous-range form; the user
    expresses that by un-checking the Step checkbox. RandomSearch /
    Bayesian accept it; Grid would refuse to enumerate, but that's
    enforced downstream, not here."""
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["slope"]
    row._float_step_used.setChecked(False)
    rng = row.range_spec()
    assert isinstance(rng, FloatRange)
    assert rng.step is None


def test_float_log_toggle_nudges_low_above_zero(qapp: QApplication) -> None:
    """FloatRange(log=True) requires low > 0. Toggling Log on while
    low is 0.0 must auto-nudge the low spinbox so the next
    ``build_search_space`` doesn't raise."""
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["slope"]
    row._float_low.setValue(0.0)
    row._float_log.setChecked(True)
    assert row._float_low.value() > 0


# ─── categorical row ───────────────────────────────────────────────────────


def test_categorical_row_starts_with_all_choices_checked(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["mode"]
    lst = row.findChildren(QListWidget)[0]
    states = [lst.item(i).checkState() for i in range(lst.count())]
    assert states == [Qt.CheckState.Checked] * lst.count()


def test_categorical_row_range_spec_returns_selected_choices(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["mode"]
    lst = row.findChildren(QListWidget)[0]
    # Uncheck the "both" entry — the remaining selection is two-element.
    for i in range(lst.count()):
        if lst.item(i).data(Qt.ItemDataRole.UserRole) == "both":
            lst.item(i).setCheckState(Qt.CheckState.Unchecked)
    rng = row.range_spec()
    assert isinstance(rng, CategoricalChoices)
    assert set(rng.choices) == {"long_only", "short_only"}


def test_categorical_row_empty_selection_falls_back_to_all(qapp: QApplication) -> None:
    """An entirely-unchecked categorical row would crash
    ``CategoricalChoices(choices=())``; we fall back to the full set
    so the UI is forgiving."""
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    row = editor._rows["mode"]
    lst = row.findChildren(QListWidget)[0]
    for i in range(lst.count()):
        lst.item(i).setCheckState(Qt.CheckState.Unchecked)
    rng = row.range_spec()
    assert isinstance(rng, CategoricalChoices)
    assert len(rng.choices) == 3


# ─── variable-checkbox + search-space ──────────────────────────────────────


def test_pinned_row_drops_out_of_variable_names(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    editor._rows["mode"]._variable_cb.setChecked(False)
    assert set(editor.variable_param_names()) == {"fast", "slope"}


def test_build_search_space_only_uses_variable_rows(qapp: QApplication) -> None:
    """Pinned rows must NOT appear in the search-space overrides
    (the optimizer would otherwise sweep them at descriptor default)."""
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    editor._rows["mode"]._variable_cb.setChecked(False)
    space = editor.build_search_space()
    assert set(space.ranges) == {"fast", "slope"}


def test_build_search_space_with_log_float(qapp: QApplication) -> None:
    """End-to-end: log=True survives a round-trip through the editor."""
    editor = RangeEditor()
    editor.set_strategy(_LogFloat)
    row = editor._rows["lr"]
    assert isinstance(row.range_spec(), FloatRange)
    space = editor.build_search_space()
    rng = space.ranges["lr"]
    assert isinstance(rng, FloatRange)
    assert rng.log is True


# ─── signal ────────────────────────────────────────────────────────────────


def test_ranges_changed_signal_fires_on_edit(qapp: QApplication) -> None:
    editor = RangeEditor()
    editor.set_strategy(_AllThreeParams)
    fired: list[None] = []
    editor.rangesChanged.connect(lambda: fired.append(None))
    editor._rows["fast"]._int_low.setValue(15)
    assert len(fired) >= 1
