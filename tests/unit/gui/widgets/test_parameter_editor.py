"""Tests for `tradeview.gui.widgets.parameter_editor.ParameterEditor`.

The editor is auto-generated from `Strategy.parameters()`, so each
declared `Param` descriptor must map to exactly one widget of the
right Qt class with the right configuration. We assert:

* IntParam → QSpinBox; min/max/step come from the descriptor; initial
  value is the default.
* FloatParam → QDoubleSpinBox; min/max/step come from the descriptor;
  decimals derived from `step` (the number of fractional digits in the
  step string).
* CategoricalParam → QComboBox; items match `choices`; current text
  matches `default`.
* Edit any widget → `parametersChanged` signal fires with the full
  current dict (so consumers don't have to track which one changed).
* `values()` returns the current state as a dict — used by the test
  to assert without depending on signal capture.
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QDoubleSpinBox, QSpinBox

from tradeview.gui.widgets.parameter_editor import ParameterEditor
from tradeview.optimization.params import CategoricalParam, FloatParam, IntParam
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


class _AllThreeParams(Strategy):
    version = "0.1.0"
    fast = IntParam(default=20, low=2, high=200, step=1)
    slope = FloatParam(default=0.5, low=0.0, high=1.0, step=0.05)
    mode = CategoricalParam(default="both", choices=["long_only", "short_only", "both"])

    def on_bar(self, ctx: StrategyContext, bar: Any) -> None:  # pragma: no cover
        pass


def test_editor_generates_one_widget_per_param(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    assert set(editor.widgets) == {"fast", "slope", "mode"}


def test_int_param_creates_spinbox(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    w = editor.widgets["fast"]
    assert isinstance(w, QSpinBox)
    assert w.minimum() == 2
    assert w.maximum() == 200
    assert w.singleStep() == 1
    assert w.value() == 20


def test_float_param_creates_doublespinbox(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    w = editor.widgets["slope"]
    assert isinstance(w, QDoubleSpinBox)
    assert w.minimum() == pytest.approx(0.0)
    assert w.maximum() == pytest.approx(1.0)
    assert w.singleStep() == pytest.approx(0.05)
    # step 0.05 → at least 2 decimal places.
    assert w.decimals() >= 2
    assert w.value() == pytest.approx(0.5)


def test_categorical_param_creates_combobox(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    w = editor.widgets["mode"]
    assert isinstance(w, QComboBox)
    items = [w.itemText(i) for i in range(w.count())]
    assert items == ["long_only", "short_only", "both"]
    assert w.currentText() == "both"


def test_values_returns_current_state(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    assert editor.values() == {"fast": 20, "slope": 0.5, "mode": "both"}


def test_parameters_changed_signal_fires_on_int_edit(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    received: list[dict[str, object]] = []
    editor.parametersChanged.connect(received.append)
    spin = editor.widgets["fast"]
    assert isinstance(spin, QSpinBox)
    spin.setValue(50)
    assert received[-1] == {"fast": 50, "slope": 0.5, "mode": "both"}


def test_parameters_changed_signal_fires_on_float_edit(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    received: list[dict[str, object]] = []
    editor.parametersChanged.connect(received.append)
    dspin = editor.widgets["slope"]
    assert isinstance(dspin, QDoubleSpinBox)
    dspin.setValue(0.85)
    assert received[-1]["slope"] == pytest.approx(0.85)


def test_parameters_changed_signal_fires_on_categorical_edit(qapp: QApplication) -> None:
    editor = ParameterEditor(_AllThreeParams)
    received: list[dict[str, object]] = []
    editor.parametersChanged.connect(received.append)
    combo = editor.widgets["mode"]
    assert isinstance(combo, QComboBox)
    combo.setCurrentText("long_only")
    assert received[-1]["mode"] == "long_only"


def test_strategy_without_params_yields_empty_editor(qapp: QApplication) -> None:
    class _NoParams(Strategy):
        version = "0.1.0"

        def on_bar(self, ctx: StrategyContext, bar: Any) -> None:  # pragma: no cover
            pass

    editor = ParameterEditor(_NoParams)
    assert editor.widgets == {}
    assert editor.values() == {}
