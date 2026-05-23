"""Auto-generated range editor for an optimizer search space.

This is the optimizer-side mirror of :class:`ParameterEditor`. Where
the latter produces ONE value per parameter (for a single backtest
run), this widget produces a RANGE per parameter (for an optimizer
sweep over many points):

| Descriptor          | Row contents                                       |
|---------------------|----------------------------------------------------|
| ``IntParam``        | low + high QSpinBoxes + step QSpinBox              |
| ``FloatParam``      | low + high + step QDoubleSpinBoxes + log QCheckBox |
| ``CategoricalParam``| multi-select QListWidget                           |

Defaults seed the row from the descriptor's own ``(low, high, step)``;
the user narrows the range to focus the search. Validation matches
:class:`SearchSpace.from_strategy`: low must be <= high, step must be
> 0, log requires low > 0. The :meth:`build_search_space` call routes
through ``SearchSpace.from_strategy(..., overrides=...)`` so the same
validators run as if the user had constructed the space by hand.

A "Variable" checkbox per row lets the user pin a parameter to a
single value (the descriptor default) instead of sweeping it. Pinned
rows are omitted from ``overrides`` and the optimizer leaves them at
their descriptor default. This matters because the heatmap pane only
shows when exactly two rows are Variable -- so the user can think
about a 2D slice of a higher-dim space without rewriting the
strategy class.

Signals:
* ``rangesChanged`` -- fires whenever any sub-widget edits a value.
  Payload is the dict of name -> range-spec used by the optimizer-tab
  to update its preview ("Grid size: 480 trials").
* ``validityChanged(bool)`` -- fires when the editor's overall
  validity flips (every variable row has a positive step). The
  optimizer-tab listens to this and gates its Run button accordingly.

Polish (post-Phase-5b):

* Each row carries a *Fixed / Variable* segmented label that swaps
  colour based on the checkbox state, so the user can tell at a
  glance which rows are part of the sweep.
* When a row is *Fixed*, the low/high/step inputs are hidden and
  replaced by a read-only "= <default>" label — there's nothing to
  edit for a pinned row, and showing greyed-out inputs invites
  confused edits that don't take effect.
* IntParam rows with a tight span (``high - low <= 50``) use
  ``QSpinBox`` for low/high so the user can dial discrete values
  with the up/down keys. Wider spans fall back to the same widget
  (it scales fine) but the step default is set from the descriptor.
* FloatParam default step is ``max(descriptor.step, (high-low)/20)``
  -- twenty grid points by default, never smaller than the
  descriptor's declared step (which is the minimum meaningful
  resolution for that param).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QStackedWidget,
    QWidget,
)

from tradeview.gui.theme import colors
from tradeview.optimization.params import (
    CategoricalParam,
    FloatParam,
    IntParam,
    Param,
)
from tradeview.optimization.search_space import (
    CategoricalChoices,
    FloatRange,
    IntRange,
    SearchSpace,
)

if TYPE_CHECKING:
    from tradeview.strategy.base import Strategy

__all__ = ["RangeEditor"]


def _decimals_for_step(step: float) -> int:
    """Same heuristic as ParameterEditor — decimals enough for the step."""
    if step >= 1.0:
        return 0
    return min(6, max(1, math.ceil(-math.log10(step))))


class _Row(QWidget):
    """Internal: one row in the RangeEditor.

    Owns the per-param widgets, exposes ``is_variable``, ``range_spec``,
    ``is_step_valid`` and the change signal. The outer editor doesn't
    peek inside — each row encapsulates its own descriptor type.

    Visual structure: ``[Variable cb] [Variable/Fixed badge]
    [QStackedWidget: range-box | fixed-value-label]``. Toggling the
    checkbox swaps the stacked-widget page so the row goes from
    "sweep these bounds" to "use this constant" with no greyed-out
    cruft in between.
    """

    rangeChanged = Signal()  # noqa: N815 — Qt signal convention

    # Discrete-vs-continuous threshold for IntParam: spans <= this many
    # values feel "enumerable" (the user steps through them with the
    # spinbox arrows); spans wider than this are still QSpinBox but
    # treated as a continuous range with a meaningful default step.
    _INT_DISCRETE_THRESHOLD: ClassVar[int] = 50

    def __init__(
        self,
        name: str,
        descriptor: Param[Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.name = name
        self.descriptor = descriptor

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # "Variable" checkbox: when checked the param is swept; when
        # unchecked it stays at the descriptor default and the editor
        # omits it from the SearchSpace overrides dict.
        #
        # **Default: unchecked (FIXED).** A 12-param strategy with all
        # rows variable produces 10^15+ grid points on default ranges,
        # which is unusable. Users opt-in to varying a param, not
        # opt-out. The trial-count pre-run dialog is the safety net for
        # explicit choices that still blow up.
        self._variable_cb = QCheckBox("Variable", self)
        self._variable_cb.setChecked(False)
        self._variable_cb.toggled.connect(self._on_variable_toggled)
        layout.addWidget(self._variable_cb)

        # Small "VARIABLE" / "FIXED" badge — bold so it's readable at a
        # glance. Colour-coding via the inline stylesheet because this
        # is a tiny inline element and the QSS reuse cost isn't worth a
        # theme token.
        self._badge = QLabel("VARIABLE", self)
        font = self._badge.font()
        font.setBold(True)
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        font.setPointSize(max(font.pointSize() - 1, 8))
        self._badge.setFont(font)
        self._badge.setMinimumWidth(72)
        layout.addWidget(self._badge)

        # Stacked widget: page 0 = range inputs (variable), page 1 =
        # read-only "= <default>" label (fixed).
        self._stack = QStackedWidget(self)
        self._range_box = QWidget(self._stack)
        self._range_layout = QHBoxLayout(self._range_box)
        self._range_layout.setContentsMargins(0, 0, 0, 0)
        self._range_layout.setSpacing(4)
        self._stack.addWidget(self._range_box)

        self._fixed_label = QLabel(self._stack)
        self._fixed_label.setText(f"= {descriptor.default}")
        self._stack.addWidget(self._fixed_label)
        layout.addWidget(self._stack, 1)

        if isinstance(descriptor, IntParam):
            self._build_int(descriptor)
        elif isinstance(descriptor, FloatParam):
            self._build_float(descriptor)
        elif isinstance(descriptor, CategoricalParam):
            self._build_categorical(descriptor)
        else:  # pragma: no cover — defensive, unknown Param subclass
            raise TypeError(f"RangeEditor: unsupported Param subclass {type(descriptor).__name__}")

        # Default is FIXED (see `_variable_cb` above), so start on the
        # fixed page.
        self._apply_variable_visuals(checked=False)

    # ─── public ─────────────────────────────────────────────────────

    def is_variable(self) -> bool:
        return self._variable_cb.isChecked()

    def is_step_valid(self) -> bool:  # noqa: PLR0911
        """Return ``True`` if a Variable row has a usable step AND the
        range doesn't exceed the descriptor's declared bounds.

        Bounds-check matters because the QDoubleSpinBox can silently
        round a very small descriptor low (e.g. 1e-5) to 0.0 when the
        step's decimal precision is wider than the low's. That
        produces an override the SearchSpace validator rejects post-
        Run, but the user would prefer to see the Run button disabled
        upfront with a useful tooltip.

        * Fixed rows are always valid (they don't carry a step).
        * Categorical rows are always valid (no step concept).
        * IntParam: ``step >= 1`` AND ``low >= descriptor.low`` AND
          ``high <= descriptor.high``.
        * FloatParam: step is opt-in. If "Step" unchecked the row is
          valid step-wise (continuous range — Random/Bayesian can
          sample it). Checked → strictly positive. Bounds-check
          applies regardless; log mode additionally needs low > 0.
        """
        if not self.is_variable():
            return True
        d = self.descriptor
        if isinstance(d, IntParam):
            if self._int_step.value() < 1:
                return False
            return not (self._int_low.value() < d.low or self._int_high.value() > d.high)
        if isinstance(d, FloatParam):
            step_used = self._float_step_used.isChecked()
            if step_used and self._float_step.value() <= 0.0:
                return False
            if self._float_low.value() < d.low or self._float_high.value() > d.high:
                return False
            # Log requires a strictly positive low.
            return not (self._float_log.isChecked() and self._float_low.value() <= 0)
        return True

    def range_spec(self) -> IntRange | FloatRange | CategoricalChoices:
        """Return the current range as a SearchSpace range type.

        Caller is responsible for skipping non-variable rows; this
        returns the user-edited range regardless of the checkbox.
        """
        d = self.descriptor
        if isinstance(d, IntParam):
            return IntRange(
                low=self._int_low.value(),
                high=self._int_high.value(),
                step=max(self._int_step.value(), 1),
            )
        if isinstance(d, FloatParam):
            step = self._float_step.value() if self._float_step_used.isChecked() else None
            return FloatRange(
                low=self._float_low.value(),
                high=self._float_high.value(),
                step=step,
                log=self._float_log.isChecked(),
            )
        if isinstance(d, CategoricalParam):
            chosen = [
                self._cat_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self._cat_list.count())
                if self._cat_list.item(i).checkState() is Qt.CheckState.Checked
            ]
            # Empty list would crash CategoricalChoices; fall back to
            # the full set so the optimizer always has something to pick.
            if not chosen:
                chosen = list(d.choices)
            return CategoricalChoices(choices=tuple(chosen))
        raise TypeError(f"unsupported descriptor {type(d).__name__}")  # pragma: no cover

    # ─── builders ──────────────────────────────────────────────────

    def _build_int(self, d: IntParam) -> None:
        self._int_low = QSpinBox(self)
        self._int_low.setRange(d.low, d.high)
        self._int_low.setValue(d.low)
        self._int_high = QSpinBox(self)
        self._int_high.setRange(d.low, d.high)
        self._int_high.setValue(d.high)
        self._int_step = QSpinBox(self)
        self._int_step.setRange(1, max(d.high - d.low, 1))
        self._int_step.setValue(max(d.step, 1))
        for w, label in (
            (self._int_low, "Low"),
            (self._int_high, "High"),
            (self._int_step, "Step"),
        ):
            self._range_layout.addWidget(QLabel(label, self))
            self._range_layout.addWidget(w)
            w.valueChanged.connect(self._on_changed)
        self._range_layout.addStretch(1)

    def _build_float(self, d: FloatParam) -> None:
        # Sensible default step: twenty grid-points across the range,
        # but never finer than the descriptor's declared step (which
        # encodes the minimum resolution that's meaningful for the
        # param). If neither is informative, fall back to 1% of the
        # span so the spinbox arrows produce a perceptible change.
        span = d.high - d.low
        twenty_pts = span / 20.0 if span > 0 else 0.01
        step = max(d.step, twenty_pts) if d.step is not None else max(twenty_pts, 0.01)
        decimals = _decimals_for_step(step)
        # If the descriptor's `low` is smaller than the step (common
        # for params like pip_size with low=1e-5 but step=0.5), the
        # spinbox would round it to 0.00 at the step's natural
        # precision. That silently produces an invalid override range
        # (descriptor low=1e-5, edited low=0.0 ≠ allowed). Bump decimals
        # so a small low survives the round-trip through the spinbox.
        if d.low > 0:
            decimals = max(decimals, _decimals_for_step(d.low))

        self._float_low = QDoubleSpinBox(self)
        self._float_low.setDecimals(decimals)
        self._float_low.setRange(d.low, d.high)
        self._float_low.setValue(d.low)

        self._float_high = QDoubleSpinBox(self)
        self._float_high.setDecimals(decimals)
        self._float_high.setRange(d.low, d.high)
        self._float_high.setValue(d.high)

        # Step is opt-in for FloatRange: if the box is unchecked we
        # pass `step=None` (continuous), letting Random/Bayesian sample
        # smoothly. Grid would then refuse to enumerate this param --
        # that constraint is enforced one layer up.
        self._float_step_used = QCheckBox("Step", self)
        self._float_step_used.setChecked(d.step is not None)
        self._float_step = QDoubleSpinBox(self)
        self._float_step.setDecimals(decimals + 1)
        self._float_step.setRange(1e-9, d.high - d.low)
        self._float_step.setValue(step)
        self._float_step.setEnabled(self._float_step_used.isChecked())
        self._float_step_used.toggled.connect(self._float_step.setEnabled)
        self._float_step_used.toggled.connect(self._on_changed)

        self._float_log = QCheckBox("Log", self)
        self._float_log.setChecked(d.log)
        # Log requires low > 0; clamp on toggle.
        self._float_log.toggled.connect(self._on_log_toggled)

        for label, w in (
            ("Low", self._float_low),
            ("High", self._float_high),
        ):
            self._range_layout.addWidget(QLabel(label, self))
            self._range_layout.addWidget(w)
            w.valueChanged.connect(self._on_changed)
        self._range_layout.addWidget(self._float_step_used)
        self._range_layout.addWidget(self._float_step)
        self._range_layout.addWidget(self._float_log)
        self._range_layout.addStretch(1)
        self._float_step.valueChanged.connect(self._on_changed)

    def _build_categorical(self, d: CategoricalParam) -> None:
        self._cat_list = QListWidget(self)
        for choice in d.choices:
            item = QListWidgetItem(str(choice))
            item.setData(Qt.ItemDataRole.UserRole, choice)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self._cat_list.addItem(item)
        self._cat_list.setMaximumHeight(80)  # compact in the optimizer tab
        self._cat_list.itemChanged.connect(self._on_changed)
        self._range_layout.addWidget(self._cat_list, 1)

    # ─── callbacks ─────────────────────────────────────────────────

    def _on_variable_toggled(self, checked: bool) -> None:
        self._apply_variable_visuals(checked=checked)
        self.rangeChanged.emit()

    def _apply_variable_visuals(self, *, checked: bool) -> None:
        """Swap the stacked-widget page + repaint the badge.

        Variable rows show the range inputs and a green-ish badge.
        Fixed rows show the read-only default and a grey badge — no
        disabled controls cluttering the row.
        """
        # Page 0 = range inputs, page 1 = read-only fixed display.
        self._stack.setCurrentIndex(0 if checked else 1)
        if checked:
            self._badge.setText("VARIABLE")
            # Accent colour from the theme palette; the badge is a
            # tiny inline element so the inline stylesheet is cheap.
            self._badge.setStyleSheet(f"color: {colors.accent_primary}; letter-spacing: 1px;")
        else:
            self._badge.setText("FIXED")
            self._badge.setStyleSheet(f"color: {colors.text_secondary}; letter-spacing: 1px;")

    def _on_changed(self, *_unused: object) -> None:
        self.rangeChanged.emit()

    def _on_log_toggled(self, checked: bool) -> None:
        # FloatRange(log=True) requires low > 0; nudge the low spinbox
        # the moment the user enables log so the next build_search_space
        # call doesn't raise.
        if checked and self._float_low.value() <= 0:
            # Use the smallest representable step so the user sees the
            # widget react. They can re-edit afterwards.
            self._float_low.setValue(max(self._float_step.value(), 1e-6))
        self._on_changed()


class RangeEditor(QWidget):
    """Auto-generated range editor for a single strategy class.

    Public surface:
    * ``set_strategy(cls)`` -- rebuild the rows for a new strategy.
    * ``build_search_space() -> SearchSpace`` -- materialise the user's
      edits as a SearchSpace, validated via ``from_strategy(overrides=)``.
    * ``rangesChanged`` -- fired on any edit.
    """

    rangesChanged = Signal()  # noqa: N815 — Qt signal convention
    validityChanged = Signal(bool)  # noqa: N815 — Qt signal convention

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._strategy_cls: type[Strategy] | None = None
        self._rows: dict[str, _Row] = {}
        # Cached so we only emit ``validityChanged`` on actual flips,
        # not on every keystroke that keeps validity unchanged.
        self._last_valid: bool = True
        self._last_invalid_name: str | None = None
        self._form_layout = QFormLayout(self)
        self._form_layout.setSpacing(6)
        self._empty_label = QLabel("Pick a strategy above to configure its parameter ranges.", self)
        self._empty_label.setWordWrap(True)
        self._form_layout.addRow(self._empty_label)

    # ─── public ─────────────────────────────────────────────────────

    def set_strategy(self, strategy_cls: type[Strategy] | None) -> None:
        """Rebuild the editor for ``strategy_cls``. ``None`` clears it."""
        self._strategy_cls = strategy_cls
        self._clear_rows()
        if strategy_cls is None:
            self._empty_label.setText("Pick a strategy above to configure its parameter ranges.")
            self._empty_label.setVisible(True)
            return
        params = strategy_cls.parameters()
        if not params:
            self._empty_label.setText(
                f"{strategy_cls.__name__} declares no parameters — nothing to sweep."
            )
            self._empty_label.setVisible(True)
            return
        self._empty_label.setVisible(False)
        for name, descriptor in params.items():
            row = _Row(name, descriptor, self)
            row.rangeChanged.connect(self.rangesChanged.emit)
            row.rangeChanged.connect(self._reevaluate_validity)
            self._form_layout.addRow(name, row)
            self._rows[name] = row
        self.rangesChanged.emit()
        self._reevaluate_validity()

    def build_search_space(self) -> SearchSpace:
        """Construct the SearchSpace from current rows.

        Pinned rows (Variable unchecked) are NOT in the overrides
        dict, so the SearchSpace uses each one's descriptor default
        for every trial. The validator runs the same checks it would
        run for a hand-written SearchSpace.
        """
        if self._strategy_cls is None:
            raise RuntimeError("RangeEditor.build_search_space called before set_strategy")
        overrides: dict[str, Any] = {}
        variable_names: list[str] = []
        for name, row in self._rows.items():
            if not row.is_variable():
                continue
            overrides[name] = row.range_spec()
            variable_names.append(name)
        # SearchSpace.from_strategy raises on invalid combinations
        # (e.g. low > high, step <= 0, log with low <= 0) so we bubble
        # those to the caller; the tab catches them and shows a status
        # message rather than crashing.
        return SearchSpace.from_strategy(
            self._strategy_cls,
            only=variable_names if variable_names else None,
            overrides=overrides,
        )

    def variable_param_names(self) -> list[str]:
        """The list of parameter names currently set Variable.

        The heatmap pane needs this: a 2D heatmap requires exactly
        two variable params; otherwise the pane hides itself.
        """
        return [name for name, row in self._rows.items() if row.is_variable()]

    def is_valid(self) -> bool:
        """``True`` if every variable row has a positive step.

        The optimizer-tab uses this to gate its Run button — running
        with a zero-step on a variable param would raise from inside
        :meth:`build_search_space` (``FloatRange: step must be > 0``),
        so we surface the constraint up-front.
        """
        return all(row.is_step_valid() for row in self._rows.values())

    def first_invalid_param_name(self) -> str | None:
        """Name of the first variable row with an invalid step, or
        ``None`` if every row is valid. Used to compose a precise
        tooltip on the disabled Run button."""
        for name, row in self._rows.items():
            if not row.is_step_valid():
                return name
        return None

    # ─── internals ─────────────────────────────────────────────────

    def _reevaluate_validity(self) -> None:
        """Emit ``validityChanged`` when overall validity flips.

        Connected to every row's ``rangeChanged`` signal so the
        optimizer-tab can gate its Run button without polling.
        """
        now_valid = self.is_valid()
        now_invalid_name = self.first_invalid_param_name()
        if now_valid != self._last_valid or now_invalid_name != self._last_invalid_name:
            self._last_valid = now_valid
            self._last_invalid_name = now_invalid_name
            self.validityChanged.emit(now_valid)

    def _clear_rows(self) -> None:
        """Remove every row widget and reset the layout.

        QFormLayout doesn't have a one-shot "clear" — we walk in
        reverse so removing one row doesn't shift indices that the
        next iteration would touch.
        """
        for i in reversed(range(self._form_layout.rowCount())):
            self._form_layout.removeRow(i)
        # The empty label gets deleted along with the row above; re-add
        # it so the widget is never blank.
        self._rows.clear()
        self._empty_label = QLabel("", self)
        self._empty_label.setWordWrap(True)
        self._form_layout.addRow(self._empty_label)
