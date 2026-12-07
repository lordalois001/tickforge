"""Auto-generated parameter editor for a `Strategy` subclass.

Walks `cls.parameters()` and produces one Qt widget per declared
`Param` descriptor:

| Descriptor          | Widget           |
|---------------------|------------------|
| `IntParam`          | `QSpinBox`       |
| `FloatParam`        | `QDoubleSpinBox` |
| `CategoricalParam`  | `QComboBox`      |

The editor emits `parametersChanged(dict)` whenever any widget edits
its value — consumers don't need to track which widget changed. The
dict is the **complete** current state, not a delta, so a downstream
backtest runner can just take it as-is.

This widget is part of the Phase-4 GUI scaffold; live validation
(rejecting out-of-range manual entries with a red border) is on the
roadmap but currently relies on Qt's built-in spinbox clamping.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QSpinBox,
    QWidget,
)

from tickforge.gui.widgets.forms import left_aligned
from tickforge.optimization.params import CategoricalParam, FloatParam, IntParam

if TYPE_CHECKING:
    from tickforge.strategy.base import Strategy

__all__ = ["ParameterEditor"]


def _decimals_for_step(step: float) -> int:
    """Return enough decimals to display `step` without rounding to 0.

    `step=0.05` → 2. `step=0.001` → 3. `step=1` → 0. Caps at 6 so the
    spinbox doesn't show absurd precision for tiny steps.
    """
    if step >= 1.0:
        return 0
    # log10 of step; ceil to the next integer of fractional digits.
    return min(6, max(1, math.ceil(-math.log10(step))))


class ParameterEditor(QWidget):
    """Auto-generated parameter editor for a single strategy class.

    Public surface:
    * `widgets: dict[str, QWidget]` — name → live editor widget.
    * `values() -> dict[str, Any]` — current value of every param.
    * `parametersChanged(dict)` — emitted on any user edit.
    """

    parametersChanged = Signal(dict)  # noqa: N815 — Qt signal convention

    def __init__(self, strategy_cls: type[Strategy], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._strategy_cls = strategy_cls
        self.widgets: dict[str, QWidget] = {}
        self._layout = left_aligned(QFormLayout(self))
        # Tight vertical rhythm; spacing/margins picked up via theme QSS.
        for name, descriptor in strategy_cls.parameters().items():
            widget = self._build_widget(name, descriptor)
            self.widgets[name] = widget
            widget.setToolTip(name)
            self._layout.addRow(name.replace("_", " ").capitalize(), widget)
        self.setLayout(self._layout)

    # ─── public API ──────────────────────────────────────────────────

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, widget in self.widgets.items():
            if isinstance(widget, QSpinBox | QDoubleSpinBox):
                out[name] = widget.value()
            elif isinstance(widget, QComboBox):
                out[name] = widget.currentText()
            else:  # pragma: no cover — defensive, shouldn't happen
                raise TypeError(f"unsupported widget type for {name!r}: {type(widget)!r}")
        return out

    # ─── internals ──────────────────────────────────────────────────

    def _build_widget(self, name: str, descriptor: Any) -> QWidget:
        if isinstance(descriptor, IntParam):
            return self._build_int(descriptor)
        if isinstance(descriptor, FloatParam):
            return self._build_float(descriptor)
        if isinstance(descriptor, CategoricalParam):
            return self._build_categorical(descriptor)
        raise TypeError(
            f"ParameterEditor: unsupported Param subclass for {name!r}: {type(descriptor).__name__}"
        )

    def _build_int(self, p: IntParam) -> QSpinBox:
        w = QSpinBox(self)
        w.setRange(p.low, p.high)
        w.setSingleStep(p.step)
        w.setValue(p.default)
        w.valueChanged.connect(self._emit_changed)
        return w

    def _build_float(self, p: FloatParam) -> QDoubleSpinBox:
        w = QDoubleSpinBox(self)
        # FloatParam.step is optional; fall back to (range / 100) when
        # the user didn't pick one. Decimals derive from the effective
        # step so the spinbox shows enough digits.
        step = p.step if p.step is not None else max((p.high - p.low) / 100.0, 0.01)
        w.setDecimals(_decimals_for_step(step))
        w.setRange(p.low, p.high)
        w.setSingleStep(step)
        w.setValue(p.default)
        w.valueChanged.connect(self._emit_changed)
        return w

    def _build_categorical(self, p: CategoricalParam) -> QComboBox:
        w = QComboBox(self)
        for choice in p.choices:
            w.addItem(str(choice))
        # currentText must be set after the items exist.
        idx = w.findText(str(p.default))
        if idx >= 0:
            w.setCurrentIndex(idx)
        w.currentTextChanged.connect(self._emit_changed)
        return w

    def _emit_changed(self, *_unused: object) -> None:
        self.parametersChanged.emit(self.values())
