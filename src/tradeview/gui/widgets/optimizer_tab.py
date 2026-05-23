"""Optimizer tab — configure + run + browse parameter sweeps.

Sits in :class:`BottomTabs` under the new "Optimizer" slot. Hosts
the whole UX for a sweep:

* Configuration form: strategy + method (Grid/Random/Bayesian) +
  symbol + date range + objective + workers + trials + persist-Optuna
  checkbox.
* :class:`RangeEditor` auto-generated from the picked strategy's
  parameters.
* Action row: Run / Stop buttons + progress bar + status label + ETA.
* Output split: trials table on the left + :class:`OptimizerHeatmapPane`
  on the right. The trials table tracks status (incl. cached) and
  emits a ``replayRequested(Trial)`` signal when the user double-clicks
  a row.
* "Open Optuna Dashboard" button (enabled only for Bayesian +
  persist-Optuna checked).

The tab does NO I/O. The :class:`MainWindow` listens for the three
signals (``optimizerRunRequested``, ``optimizerStopRequested``,
``replayRequested``) and orchestrates the runner / dashboard
subprocess / cache-hit dialog.

Memory hygiene: only compact ``Trial`` dataclasses are held in the
table model. The objective surface is recomputed from the same
trial list on each :meth:`add_trial` call, so we don't keep parallel
buffers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from tradeview.gui.theme import colors
from tradeview.gui.widgets.optimizer_heatmap import OptimizerHeatmapPane
from tradeview.gui.widgets.range_editor import RangeEditor
from tradeview.optimization.trial import Trial
from tradeview.strategy.base import Strategy

__all__ = [
    "OptimizerMethod",
    "OptimizerRunRequest",
    "OptimizerTab",
    "OptimizerTabState",
]


class OptimizerMethod(StrEnum):
    """Optimizer family the user picked."""

    GRID = "grid"
    RANDOM = "random"
    BAYESIAN = "bayesian"


_OBJECTIVES: tuple[str, ...] = (
    "sharpe",
    "calmar",
    "profit_factor",
    "total_pnl",
    "neg_max_drawdown",
)


class OptimizerTabState(StrEnum):
    """UI state lifecycle. Drives Run / Stop button enablement."""

    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class OptimizerRunRequest:
    """Payload of ``optimizerRunRequested`` — fully realised config.

    The tab does not own the strategy registry; ``strategy_cls`` is
    looked up by :class:`MainWindow` from its own discovery result
    before forwarding the request to the runner.
    """

    strategy_cls: type[Strategy]
    method: OptimizerMethod
    symbol: str
    start: datetime
    end: datetime
    objective_name: str
    n_workers: int
    n_trials: int
    persist_optuna: bool
    seed: int | None = None
    # Search space resolution: the tab passes the RangeEditor's
    # build_search_space() output via a tuple of (param_name -> Range)
    # so MainWindow doesn't need to depend on RangeEditor internals.
    search_space_overrides: dict[str, Any] = field(default_factory=dict)
    variable_param_names: tuple[str, ...] = ()


# Column order for the trials table.
_TABLE_COLUMNS = ("#", "Status", "Objective", "Duration", "Params")


class OptimizerTab(QWidget):
    """Optimizer configuration + live results.

    Signals
    -------
    ``optimizerRunRequested(OptimizerRunRequest)`` — Run clicked, all
        inputs validated.
    ``optimizerStopRequested()`` — Stop clicked; the host should set
        its drain-event but let in-flight trials finish.
    ``replayRequested(Trial)`` — user double-clicked a row; host
        opens the replay (or shows the cache-hit dialog first if
        the trial is cached).
    """

    optimizerRunRequested = Signal(object)  # noqa: N815 — Qt convention
    optimizerStopRequested = Signal()  # noqa: N815 — Qt convention
    replayRequested = Signal(object)  # noqa: N815 — Qt convention

    def __init__(self, parent: QWidget | None = None) -> None:  # noqa: PLR0915
        super().__init__(parent)
        self._strategies: dict[str, type[Strategy]] = {}
        self._state: OptimizerTabState = OptimizerTabState.IDLE
        self._trials: list[Trial] = []
        self._run_start_time: datetime | None = None
        self._in_flight: int = 0
        # Variable param names captured at run-start so heatmap render
        # uses the configuration we submitted with, not whatever the
        # user is currently editing.
        self._run_variable_names: tuple[str, ...] = ()
        self._run_method: OptimizerMethod = OptimizerMethod.GRID
        self._planned_trials: int = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(11, 11, 11, 11)
        outer.setSpacing(11)

        # ─── config form ─────────────────────────────────────────────
        config = QGroupBox("Configuration", self)
        cfg_form = QFormLayout(config)
        cfg_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        cfg_form.setSpacing(8)

        self._strategy_combo = QComboBox(self)
        self._strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)
        cfg_form.addRow("Strategy:", self._strategy_combo)

        self._method_combo = QComboBox(self)
        for m in OptimizerMethod:
            self._method_combo.addItem(m.value.title(), m)
        cfg_form.addRow("Method:", self._method_combo)

        self._symbol_combo = QComboBox(self)
        cfg_form.addRow("Symbol:", self._symbol_combo)

        end_default = datetime.now(UTC).replace(microsecond=0)
        start_default = end_default - timedelta(days=30)
        self._start_edit = QDateTimeEdit(
            QDateTime.fromString(
                start_default.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate
            ),
            self,
        )
        self._end_edit = QDateTimeEdit(
            QDateTime.fromString(end_default.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate),
            self,
        )
        for edit in (self._start_edit, self._end_edit):
            edit.setDisplayFormat("yyyy-MM-dd HH:mm")
            edit.setCalendarPopup(True)
        cfg_form.addRow("Start:", self._start_edit)
        cfg_form.addRow("End:", self._end_edit)

        self._objective_combo = QComboBox(self)
        for name in _OBJECTIVES:
            self._objective_combo.addItem(name)
        cfg_form.addRow("Objective:", self._objective_combo)

        self._workers_spin = QSpinBox(self)
        self._workers_spin.setRange(1, 32)
        self._workers_spin.setValue(4)
        cfg_form.addRow("Workers:", self._workers_spin)

        self._trials_spin = QSpinBox(self)
        self._trials_spin.setRange(1, 100_000)
        self._trials_spin.setValue(50)
        cfg_form.addRow("Trials:", self._trials_spin)

        self._persist_cb = QCheckBox("Persist Optuna study (enables dashboard)", self)
        cfg_form.addRow("", self._persist_cb)

        outer.addWidget(config)

        # ─── range editor ────────────────────────────────────────────
        range_box = QGroupBox("Parameter Ranges", self)
        range_box_layout = QVBoxLayout(range_box)
        range_box_layout.setContentsMargins(8, 8, 8, 8)
        self._range_editor = RangeEditor(self)
        # When any variable row has a non-positive step the Run button
        # must be disabled with a tooltip naming the offending param --
        # otherwise the user sees a generic "Invalid range" only after
        # clicking Run, which is the regression that motivated this
        # entire fix (German-locale ``0,00001`` parsing to ``0.0``).
        self._range_editor.validityChanged.connect(self._on_range_validity_changed)
        range_box_layout.addWidget(self._range_editor)
        outer.addWidget(range_box)

        # ─── action row ──────────────────────────────────────────────
        action_row = QHBoxLayout()
        self._run_btn = QPushButton("Run Optimizer", self)
        self._run_btn.clicked.connect(self._on_run_clicked)
        action_row.addWidget(self._run_btn)
        self._stop_btn = QPushButton("Stop", self)
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        action_row.addWidget(self._stop_btn)
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        action_row.addWidget(self._progress, 1)
        self._status_label = QLabel("Idle.", self)
        self._status_label.setStyleSheet(f"color: {colors.text_secondary};")
        action_row.addWidget(self._status_label)
        self._dashboard_btn = QPushButton("Open Optuna Dashboard", self)
        self._dashboard_btn.setEnabled(False)
        self._dashboard_btn.setToolTip(
            "Available for Bayesian runs with 'Persist Optuna study' checked."
        )
        action_row.addWidget(self._dashboard_btn)
        outer.addLayout(action_row)

        # ─── output split ────────────────────────────────────────────
        split = QSplitter(Qt.Orientation.Horizontal, self)
        self._table_model = QStandardItemModel(self)
        self._table_model.setHorizontalHeaderLabels(list(_TABLE_COLUMNS))
        self._table = QTableView(self)
        self._table.setModel(self._table_model)
        self._table.setSortingEnabled(True)
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._table.doubleClicked.connect(self._on_row_double_clicked)
        split.addWidget(self._table)
        self._heatmap = OptimizerHeatmapPane(self)
        split.addWidget(self._heatmap)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 1)
        outer.addWidget(split, 1)

        # Wire dashboard-button enablement.
        self._persist_cb.toggled.connect(self._refresh_dashboard_btn)
        self._method_combo.currentIndexChanged.connect(self._refresh_dashboard_btn)
        # Initial sync.
        self._refresh_dashboard_btn()

    # ─── public setters used by MainWindow ───────────────────────────

    def set_strategies(self, strategies: dict[str, type[Strategy]]) -> None:
        """Populate the strategy combo from the discovery registry."""
        self._strategies = dict(strategies)
        prev = self._strategy_combo.currentText()
        self._strategy_combo.blockSignals(True)
        self._strategy_combo.clear()
        for name in strategies:
            self._strategy_combo.addItem(name)
        # Restore prior selection where possible so a re-discovery
        # doesn't jolt the user's selected strategy.
        idx = self._strategy_combo.findText(prev)
        if idx >= 0:
            self._strategy_combo.setCurrentIndex(idx)
        self._strategy_combo.blockSignals(False)
        # Force range-editor rebuild for the (possibly new) current.
        self._on_strategy_changed(self._strategy_combo.currentIndex())

    def set_symbols(self, symbols: list[str]) -> None:
        prev = self._symbol_combo.currentText()
        self._symbol_combo.blockSignals(True)
        self._symbol_combo.clear()
        for s in symbols:
            self._symbol_combo.addItem(s)
        idx = self._symbol_combo.findText(prev)
        if idx >= 0:
            self._symbol_combo.setCurrentIndex(idx)
        self._symbol_combo.blockSignals(False)

    def set_dashboard_handler(self, handler: Any) -> None:
        """Attach a click handler for "Open Optuna Dashboard".

        The host wires this to its own subprocess launcher. We
        accept ``Any`` so the host can pass a lambda, a partial, or
        a method bound to its own state.
        """
        self._dashboard_btn.clicked.connect(handler)

    # ─── lifecycle ──────────────────────────────────────────────────

    def set_state(self, state: OptimizerTabState, message: str = "") -> None:
        """Drive the action-row + progress visuals.

        Idempotent — calling with the current state simply refreshes
        the label and button enablement, which is useful during
        STOPPING when the in-flight counter ticks down.
        """
        self._state = state
        if state is OptimizerTabState.IDLE:
            self._run_btn.setEnabled(True)
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText("Stop")
            self._status_label.setText(message or "Idle.")
        elif state is OptimizerTabState.RUNNING:
            self._run_btn.setEnabled(False)
            self._stop_btn.setEnabled(True)
            self._stop_btn.setText("Stop")
            self._status_label.setText(message or "Running…")
        elif state is OptimizerTabState.STOPPING:
            self._run_btn.setEnabled(False)
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText(f"Stopping… ({self._in_flight} in flight)")
            self._status_label.setText(message or "Stopping…")
        elif state is OptimizerTabState.DONE:
            self._run_btn.setEnabled(True)
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText("Stop")
            self._status_label.setText(message or "Done.")
        elif state is OptimizerTabState.FAILED:
            self._run_btn.setEnabled(True)
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText("Stop")
            self._status_label.setText(message or "Failed.")
        self._refresh_dashboard_btn()
        # When we return to a non-running state, re-apply the range
        # validity gate so a stale tooltip / disabled Run button gets
        # corrected automatically.
        if state in (
            OptimizerTabState.IDLE,
            OptimizerTabState.DONE,
            OptimizerTabState.FAILED,
        ):
            self._on_range_validity_changed(self._range_editor.is_valid())

    def reset_for_new_run(self, n_planned_trials: int) -> None:
        """Clear the trials table, reset progress, snapshot config."""
        self._trials = []
        self._table_model.setRowCount(0)
        self._heatmap.clear()
        self._progress.setRange(0, n_planned_trials)
        self._progress.setValue(0)
        self._planned_trials = n_planned_trials
        self._run_start_time = datetime.now(UTC)
        self._in_flight = 0
        self._run_variable_names = tuple(self._range_editor.variable_param_names())
        self._run_method = self._current_method()

    def increment_in_flight(self, delta: int) -> None:
        """Adjust the worker-side in-flight counter.

        Drives the "Stopping… (N in flight)" label so the user sees
        the drain progress instead of an inert button.
        """
        self._in_flight = max(0, self._in_flight + delta)
        if self._state is OptimizerTabState.STOPPING:
            self._stop_btn.setText(f"Stopping… ({self._in_flight} in flight)")

    def add_trial(self, trial: Trial) -> None:
        """Append a finished trial to the table + update progress + ETA.

        Re-renders the heatmap from scratch each call; for 200 trials
        x 2 params that's fast enough that we don't need incremental
        updates. If the trial counts grow into 5-digit territory the
        heatmap should be debounced -- Phase 5b+ polish.
        """
        self._trials.append(trial)
        self._append_row(trial)
        self._progress.setValue(min(len(self._trials), self._planned_trials))

        # ETA: (elapsed / done) * remaining
        if self._run_start_time is not None and len(self._trials) > 0:
            elapsed = (datetime.now(UTC) - self._run_start_time).total_seconds()
            per_trial = elapsed / len(self._trials)
            remaining = max(self._planned_trials - len(self._trials), 0)
            eta_s = int(per_trial * remaining)
            self._status_label.setText(
                f"{len(self._trials)}/{self._planned_trials} done, ETA {_format_seconds(eta_s)}"
            )

        # Heatmap refresh: only when exactly two Variable params were
        # in play at run-start. Pin-checkbox edits during the run are
        # ignored — we honour the configuration as submitted.
        if len(self._run_variable_names) == 2:
            mode = "grid" if self._run_method is OptimizerMethod.GRID else "scatter"
            two_names = (
                self._run_variable_names[0],
                self._run_variable_names[1],
            )
            self._heatmap.set_trials(self._trials, two_names, mode=mode)
        else:
            self._heatmap.show_unavailable(
                "Heatmap needs exactly two variable parameters in the search space."
            )

    # ─── internals ──────────────────────────────────────────────────

    def _on_strategy_changed(self, _index: int) -> None:
        name = self._strategy_combo.currentText()
        cls = self._strategies.get(name)
        self._range_editor.set_strategy(cls)

    def _on_run_clicked(self) -> None:
        # Validate inputs and emit the run request. The host runs the
        # actual optimization; we only forward and switch into RUNNING.
        name = self._strategy_combo.currentText()
        cls = self._strategies.get(name)
        if cls is None:
            self.set_state(OptimizerTabState.FAILED, "Pick a strategy first.")
            return
        symbol = self._symbol_combo.currentText()
        if not symbol:
            self.set_state(OptimizerTabState.FAILED, "Pick a symbol first.")
            return
        start_py = self._start_edit.dateTime().toPython()
        end_py = self._end_edit.dateTime().toPython()
        # `QDateTime.toPython()` is statically typed as `object` because
        # it can also return `QDate`; narrow with assert so mypy is happy.
        assert isinstance(start_py, datetime)
        assert isinstance(end_py, datetime)
        start = start_py.replace(tzinfo=UTC)
        end = end_py.replace(tzinfo=UTC)
        if end <= start:
            self.set_state(OptimizerTabState.FAILED, "End must be after start.")
            return
        try:
            self._range_editor.build_search_space()
        except (ValueError, KeyError) as exc:
            self.set_state(OptimizerTabState.FAILED, f"Invalid range: {exc}")
            return
        method = self._current_method()
        request = OptimizerRunRequest(
            strategy_cls=cls,
            method=method,
            symbol=symbol,
            start=start,
            end=end,
            objective_name=self._objective_combo.currentText(),
            n_workers=self._workers_spin.value(),
            n_trials=self._trials_spin.value(),
            persist_optuna=self._persist_cb.isChecked(),
            variable_param_names=tuple(self._range_editor.variable_param_names()),
        )
        self.optimizerRunRequested.emit(request)

    def _on_stop_clicked(self) -> None:
        self.set_state(OptimizerTabState.STOPPING, "Stopping…")
        self.optimizerStopRequested.emit()

    def _on_row_double_clicked(self, index: Any) -> None:
        row = index.row()
        if 0 <= row < len(self._trials):
            self.replayRequested.emit(self._trials[row])

    def _current_method(self) -> OptimizerMethod:
        """Read the method combo, rehydrating the StrEnum.

        Qt's QVariant pipeline drops StrEnum identity — `currentData()`
        returns the underlying string. We rebuild the enum from the
        value (see progress.md note on the QComboBox / StrEnum trap).
        Unknown strings default to GRID so a broken combo doesn't
        crash the run path.
        """
        data = self._method_combo.currentData()
        if isinstance(data, OptimizerMethod):
            return data
        if isinstance(data, str):
            for m in OptimizerMethod:
                if m.value == data:
                    return m
        return OptimizerMethod.GRID

    def _on_range_validity_changed(self, valid: bool) -> None:
        """Gate the Run button based on the RangeEditor's step validity.

        Only meaningful while we're IDLE/DONE/FAILED — RUNNING already
        disables Run unconditionally; we don't want to *re-enable* it
        mid-run when the user edits a step. The set_state machine owns
        the RUNNING/STOPPING case; this handler defers to it.
        """
        if self._state not in (
            OptimizerTabState.IDLE,
            OptimizerTabState.DONE,
            OptimizerTabState.FAILED,
        ):
            return
        if valid:
            self._run_btn.setEnabled(True)
            self._run_btn.setToolTip("")
        else:
            bad = self._range_editor.first_invalid_param_name() or "?"
            self._run_btn.setEnabled(False)
            self._run_btn.setToolTip(f"Set step > 0 for parameter {bad}")

    def _refresh_dashboard_btn(self) -> None:
        is_bayesian = self._current_method() is OptimizerMethod.BAYESIAN
        persist = self._persist_cb.isChecked()
        ready_state = self._state in (
            OptimizerTabState.RUNNING,
            OptimizerTabState.DONE,
            OptimizerTabState.STOPPING,
        )
        self._dashboard_btn.setEnabled(is_bayesian and persist and ready_state)

    def _append_row(self, trial: Trial) -> None:
        objective_str = f"{trial.objective_value:.4f}" if trial.objective_value is not None else "—"
        duration_ms = trial.metrics.get("duration_ms") if trial.metrics else None
        duration_str = f"{int(duration_ms)} ms" if duration_ms is not None else "—"
        params_str = ", ".join(f"{k}={v}" for k, v in trial.params.items())
        # Status column carries a glyph + word so both glanceable and screen-reader-friendly.
        status_glyph = {
            "completed": "✓ done",
            "cached": "⟳ cached",
            "failed": "✗ failed",
            "running": "… running",
            "pending": "… pending",
        }.get(trial.status, trial.status)
        items = [
            QStandardItem(str(trial.trial_number)),
            QStandardItem(status_glyph),
            QStandardItem(objective_str),
            QStandardItem(duration_str),
            QStandardItem(params_str),
        ]
        # Numeric sort for #, Objective, Duration via Qt's user role.
        items[0].setData(trial.trial_number, Qt.ItemDataRole.UserRole)
        if trial.objective_value is not None:
            items[2].setData(float(trial.objective_value), Qt.ItemDataRole.UserRole)
        if duration_ms is not None:
            items[3].setData(float(duration_ms), Qt.ItemDataRole.UserRole)
        self._table_model.appendRow(items)


def _format_seconds(s: int) -> str:
    """Render a seconds count as ``mm:ss`` or ``hh:mm:ss``."""
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{m:02d}:{sec:02d}"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{sec:02d}"
