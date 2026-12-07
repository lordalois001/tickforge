"""Optimizer tab — configure + run + browse parameter sweeps.

Sits in :class:`BottomTabs` under the new "Optimizer" slot. Hosts
the whole UX for a sweep:

* Configuration form: strategy + method (Grid/Random/Bayesian) +
  symbol + date range + objective + workers + trials + persist-Optuna
  checkbox.
* :class:`RangeEditor` auto-generated from the picked strategy's
  parameters.
* Action row: Run / Stop buttons + progress bar + status label + ETA
  + cache-hit-rate label.
* Output split: trials table on the left (with replay-best button on
  top) + :class:`OptimizerHeatmapPane` on the right. The trials table
  is sortable per column, tags cached trials with a glyph + cache icon,
  highlights the current best-objective row, and exposes a right-click
  context menu to replay a single trial. Emits ``replayRequested(Trial)``
  for both double-click and context-menu paths so the host has a single
  entry-point.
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

import qtawesome as qta
from PySide6.QtCore import QDateTime, QPoint, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from tickforge.gui.theme import colors
from tickforge.gui.widgets.forms import left_aligned
from tickforge.gui.widgets.optimizer_heatmap import OptimizerHeatmapPane
from tickforge.gui.widgets.range_editor import RangeEditor
from tickforge.optimization.trial import Trial
from tickforge.strategy.base import Strategy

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


# Column order for the trials table. Numeric columns carry their raw
# float value under ``Qt.ItemDataRole.UserRole`` so clicking a header
# sorts by the value, not the formatted string — sorting "-1234.50" as
# text would mis-rank vs a negative float.
_TABLE_COLUMNS = (
    "#",
    "Status",
    "Objective",
    "Sharpe",
    "P&L",
    "Max DD",
    "Trades",
    "Win Rate",
    "Duration",
    "Params",
)

# Threshold above which we ask the user to confirm before kicking off a
# long sweep. The ETA used here is "rough" — we don't know how long a
# single bar takes until at least one trial has finished — so the
# threshold is generous; in practice once the user sees 10000-trial
# Grid sweeps the confirmation feels welcome.
_LONG_RUN_THRESHOLD_SECONDS = 5 * 60
# Grid-search hard cap. Bayesian/Random pull their budget from the
# trials-spin form input, so the user picks the count explicitly. Grid
# builds the Cartesian product, which blows up on default ranges: 12
# variable params * ~20 grid points each = 10^15 trials. We refuse to
# run grids beyond this size and surface the count in a tooltip so the
# user can either switch to Bayesian or narrow ranges.
_GRID_MAX_TRIALS = 10_000
# How many seconds per (trial * 1000 bars) we assume when ETA is
# computed pre-run. Tuned empirically off Phase 5b benchmarks — a
# minimal-indicator strategy on M5 NQ data sat around 0.4 s per
# trial-day, which works out to ~0.0046 s per trial-bar (1m). We round
# up to keep the warning conservative.
_PRE_RUN_SECONDS_PER_TRIAL_PER_KBAR = 0.005


class OptimizerTab(QWidget):
    """Optimizer configuration + live results.

    Signals
    -------
    ``optimizerRunRequested(OptimizerRunRequest)`` — Run clicked, all
        inputs validated.
    ``optimizerStopRequested()`` — Stop clicked; the host should set
        its drain-event but let in-flight trials finish.
    ``replayRequested(Trial)`` — user double-clicked a row OR picked
        "Replay this trial" from the right-click menu OR pressed
        "Replay Best Trial"; host opens the replay (or shows the
        cache-hit dialog first if the trial is cached).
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

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        settings_page = QWidget()
        settings = QVBoxLayout(settings_page)
        settings.setContentsMargins(0, 0, 0, 0)
        settings_scroll = QScrollArea(self)
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        settings_scroll.setWidget(settings_page)
        settings_scroll.setFixedWidth(560)
        root.addWidget(settings_scroll)
        outer = QVBoxLayout()
        root.addLayout(outer, 1)
        outer.setContentsMargins(11, 11, 11, 11)
        outer.setSpacing(11)

        # ─── config form ─────────────────────────────────────────────
        config = QGroupBox("Configuration", self)
        cfg_form = left_aligned(QFormLayout(config))
        cfg_form.setSpacing(8)

        self._strategy_combo = QComboBox(self)
        self._strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)
        cfg_form.addRow("Strategy:", self._strategy_combo)

        self._method_combo = QComboBox(self)
        for m in OptimizerMethod:
            self._method_combo.addItem(m.value.title(), m)
        # Default to Bayesian: the primary use-case is a 200-500-trial
        # intelligent search. Grid is an edge-case for 1-2-param
        # heatmap visualisations and explodes catastrophically on
        # higher-dim default ranges.
        bayes_idx = self._method_combo.findData(OptimizerMethod.BAYESIAN)
        if bayes_idx >= 0:
            self._method_combo.setCurrentIndex(bayes_idx)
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
        # Default 300 reflects the primary use-case: a Bayesian sweep
        # with ~hundreds of trials. Bayesian/Random need an explicit
        # budget (the trials-spin), so we pick a workable default
        # instead of forcing the user to type one.
        self._trials_spin.setValue(300)
        cfg_form.addRow("Trials:", self._trials_spin)

        self._persist_cb = QCheckBox("Persist Optuna study (enables dashboard)", self)
        cfg_form.addRow("", self._persist_cb)

        settings.addWidget(config)

        # ─── range editor ────────────────────────────────────────────
        range_box = QGroupBox("Parameter Ranges", self)
        range_box_layout = QVBoxLayout(range_box)
        range_box_layout.setContentsMargins(8, 8, 8, 8)
        self._range_editor = RangeEditor(self)
        # The range rows are wide; they scroll on their own so the form above
        # stays fully visible.
        range_scroll = QScrollArea(range_box)
        range_scroll.setWidgetResizable(True)
        range_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        range_scroll.setMinimumHeight(260)
        range_scroll.setWidget(self._range_editor)
        range_box_layout.addWidget(range_scroll)
        settings.addWidget(range_box)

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
        # Cache-hit-rate label. Stays at "Cache: —" until the host
        # reports a hit-rate via set_cache_hit_rate(). Stream 3
        # (Optimizer perf) MAY emit a ``cacheHitRateChanged`` signal
        # which the host can route here; we don't depend on it.
        self._cache_label = QLabel("Cache: —", self)
        self._cache_label.setStyleSheet(f"color: {colors.text_secondary};")
        self._cache_label.setToolTip(
            "Number of trials served from the optimizer cache vs total finished."
        )
        action_row.addWidget(self._cache_label)
        self._dashboard_btn = QPushButton("Open Optuna Dashboard", self)
        self._dashboard_btn.setEnabled(False)
        self._dashboard_btn.setToolTip(
            "Available for Bayesian runs with 'Persist Optuna study' checked."
        )
        action_row.addWidget(self._dashboard_btn)
        outer.addLayout(action_row)

        # ─── output split ────────────────────────────────────────────
        split = QSplitter(Qt.Orientation.Horizontal, self)

        # The trials side is a small VBox: a replay-best button on
        # top + the trials QTableView underneath. The button stays
        # disabled until at least one trial completes with a finite
        # objective, so the user can't crash through to a no-op.
        trials_container = QWidget(self)
        trials_layout = QVBoxLayout(trials_container)
        trials_layout.setContentsMargins(0, 0, 0, 0)
        trials_layout.setSpacing(4)

        trials_header_row = QHBoxLayout()
        self._replay_best_btn = QPushButton(self)
        self._replay_best_btn.setIcon(qta.icon("mdi.crown", color=colors.accent_bright))
        self._replay_best_btn.setText("Replay Best Trial")
        self._replay_best_btn.setEnabled(False)
        self._replay_best_btn.setToolTip("Replay the best-objective trial as a Trade Replay run.")
        self._replay_best_btn.clicked.connect(self._on_replay_best_clicked)
        trials_header_row.addWidget(self._replay_best_btn)
        trials_header_row.addStretch(1)
        # Manual-sort indicator + reset button. Hidden until the user
        # clicks a column header — then we show "Manual sort" so the
        # user knows auto-sort by Objective is paused, and the reset
        # button restores the default order.
        self._manual_sort_label = QLabel("Manual sort", self)
        self._manual_sort_label.setStyleSheet(f"color: {colors.text_secondary};")
        self._manual_sort_label.setToolTip(
            "Auto-sort by Objective is paused because you clicked a column header."
        )
        self._manual_sort_label.setVisible(False)
        trials_header_row.addWidget(self._manual_sort_label)
        self._reset_sort_btn = QPushButton("Reset to Objective", self)
        self._reset_sort_btn.setToolTip(
            "Re-sort by Objective DESC and resume auto-sort on new trials."
        )
        self._reset_sort_btn.setEnabled(False)
        self._reset_sort_btn.clicked.connect(self._reset_sort_to_objective)
        trials_header_row.addWidget(self._reset_sort_btn)
        self._export_csv_btn = QPushButton("Export CSV", self)
        self._export_csv_btn.setToolTip("Export all trials to a CSV file.")
        self._export_csv_btn.setEnabled(False)
        self._export_csv_btn.clicked.connect(self._on_export_csv_clicked)
        trials_header_row.addWidget(self._export_csv_btn)
        trials_layout.addLayout(trials_header_row)

        self._table_model = QStandardItemModel(self)
        self._table_model.setHorizontalHeaderLabels(list(_TABLE_COLUMNS))
        # Sort by the raw values under UserRole, not by the formatted text.
        self._table_model.setSortRole(Qt.ItemDataRole.UserRole)
        self._table = QTableView(self)
        self._table.setModel(self._table_model)
        self._table.setSortingEnabled(True)
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._table.doubleClicked.connect(self._on_row_double_clicked)
        # Right-click context menu wiring: see _show_table_context_menu
        # for the actions. We use CustomContextMenu so we can hand-craft
        # the menu — the default would just be a header menu.
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_table_context_menu)
        # Cache icon is reused per cached row instead of rebuilding the
        # QIcon each add_trial — qtawesome caches internally but Python
        # round-trips still add up over 1000-trial sweeps.
        self._cache_icon = qta.icon("mdi.database", color=colors.accent_primary)
        # Auto-sort wiring. Objective col is index 2; we sort DESC by it
        # after every add_trial. A manual header click flips us into
        # manual mode (no more auto-sort) until the user resets.
        self._manual_sort_active = False
        self._sorting_programmatically = False
        header = self._table.horizontalHeader()
        if header is not None:
            header.sortIndicatorChanged.connect(self._on_sort_indicator_changed)
        trials_layout.addWidget(self._table, 1)
        split.addWidget(trials_container)

        self._heatmap = OptimizerHeatmapPane(self)
        split.addWidget(self._heatmap)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 1)
        outer.addWidget(split, 1)

        # Track the best trial by its trial_number rather than its model
        # row — auto-sort reshuffles rows, so a stored row index goes
        # stale immediately after the next add_trial. trial_number is
        # the stable identity we set into column-0 UserRole; ``_best_row``
        # is a derived view onto the current table.
        self._best_trial_number: int | None = None
        self._best_objective: float | None = None

        # Wire dashboard-button enablement.
        self._persist_cb.toggled.connect(self._refresh_dashboard_btn)
        self._method_combo.currentIndexChanged.connect(self._refresh_dashboard_btn)
        # Initial sync.
        self._refresh_dashboard_btn()

        # Wire Run-button gating. Any of these inputs changing can
        # flip the Run button between enabled / disabled — invalid
        # ranges, oversized Grid, or no Variable params at all.
        self._range_editor.validityChanged.connect(self._reevaluate_runnability)
        self._range_editor.rangesChanged.connect(self._reevaluate_runnability)
        self._method_combo.currentIndexChanged.connect(self._reevaluate_runnability)
        self._trials_spin.valueChanged.connect(self._reevaluate_runnability)
        # Initial sync; no rows yet so Run stays disabled until a
        # strategy is picked and a Variable row exists.
        self._reevaluate_runnability()

    # ─── public setters used by MainWindow ───────────────────────────

    def set_symbol(self, symbol: str) -> None:
        self._symbol_combo.setCurrentText(symbol)

    def set_data_range(self, first: datetime | None, last: datetime | None) -> None:
        """Preselect the most recent month of stored data."""
        if first is None or last is None:
            return
        end = last.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        start = max(first, end - timedelta(days=30))
        for edit, value in ((self._start_edit, start), (self._end_edit, end)):
            iso = value.strftime("%Y-%m-%dT%H:%M:%S")
            edit.setDateTime(QDateTime.fromString(iso, Qt.DateFormat.ISODate))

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

    def set_cache_hit_rate(self, n_hits: int, n_total: int) -> None:
        """Render "Cache: H / T (pct%)" in the action-row label.

        Code defensively — the host may not know its hit rate (no
        cache instrumented yet); call ``reset_cache_hit_rate`` to
        flip back to "Cache: —". Always safe to call multiple times.
        """
        if n_total <= 0:
            self._cache_label.setText("Cache: —")
            return
        pct = round(n_hits / n_total * 100)
        self._cache_label.setText(f"Cache: {n_hits} / {n_total} ({pct}%)")

    def reset_cache_hit_rate(self) -> None:
        """Flip the cache-hit label back to its idle dash."""
        self._cache_label.setText("Cache: —")

    # ─── lifecycle ──────────────────────────────────────────────────

    def set_state(self, state: OptimizerTabState, message: str = "") -> None:
        """Drive the action-row + progress visuals.

        Idempotent — calling with the current state simply refreshes
        the label and button enablement, which is useful during
        STOPPING when the in-flight counter ticks down.
        """
        self._state = state
        if state is OptimizerTabState.IDLE:
            # Defer to the validity gate — set_state's "enabled" is a
            # lower-bound for IDLE; ranges may still be invalid.
            self._run_btn.setEnabled(True)
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText("Stop")
            self._status_label.setText(message or "Idle.")
            self._reevaluate_runnability()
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
            self._reevaluate_runnability()
        elif state is OptimizerTabState.FAILED:
            self._run_btn.setEnabled(True)
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText("Stop")
            self._status_label.setText(message or "Failed.")
            self._reevaluate_runnability()
        self._refresh_dashboard_btn()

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
        # Reset best-trial state. The replay-best button stays disabled
        # until at least one trial reports a finite objective.
        self._best_trial_number = None
        self._best_objective = None
        self._replay_best_btn.setEnabled(False)
        self._export_csv_btn.setEnabled(False)
        # Resume auto-sort on the new run.
        self._manual_sort_active = False
        self._manual_sort_label.setVisible(False)
        self._reset_sort_btn.setEnabled(False)
        self.reset_cache_hit_rate()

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
        self._update_cache_hit_rate_from_trials()
        self._export_csv_btn.setEnabled(True)
        # Auto-sort by Objective DESC unless the user has manually
        # sorted the table. Sort BEFORE updating the best-row highlight
        # so the row we paint is the row that survives the sort.
        if not self._manual_sort_active:
            self._sort_by_objective_desc()
        self._maybe_update_best(trial)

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
            space = self._range_editor.build_search_space()
        except (ValueError, KeyError) as exc:
            self.set_state(OptimizerTabState.FAILED, f"Invalid range: {exc}")
            return
        method = self._current_method()
        # Long-run confirmation: pre-run ETA above the threshold pops
        # a Yes/No box. Grid uses the actual space size; Random / Bayesian
        # use the trials spin. The host still re-derives the budget from
        # the optimizer instance — this is purely the user-facing
        # confirmation gate.
        if method is OptimizerMethod.GRID:
            grid_size = space.size()
            planned_trials = grid_size if grid_size is not None else self._trials_spin.value()
        else:
            planned_trials = self._trials_spin.value()
        eta_seconds = _estimate_run_seconds(
            n_trials=planned_trials,
            start=start,
            end=end,
            workers=self._workers_spin.value(),
        )
        if eta_seconds > _LONG_RUN_THRESHOLD_SECONDS:
            eta_minutes = max(eta_seconds // 60, 1)
            answer = QMessageBox.question(
                self,
                "Long optimizer run",
                f"{planned_trials:,} trials x ~{(end - start).days} days "
                f"~= {eta_minutes:,} min estimated wall-clock. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.set_state(OptimizerTabState.IDLE, "Run cancelled.")
                return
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
        trial = self._trial_at_view_row(index.row())
        if trial is not None:
            self.replayRequested.emit(trial)

    def _show_table_context_menu(self, pos: QPoint) -> None:
        """Right-click on a trial row → "Replay this trial as Backtest".

        We route through ``replayRequested`` so the host handler stays
        a single entry-point (the cache-hit dialog logic, run-id
        lookup, status hints — all of that lives in MainWindow). The
        menu only appears on data rows; right-clicks on the header or
        empty space produce nothing rather than a stub menu.
        """
        index = self._table.indexAt(pos)
        if not index.isValid():
            return
        trial = self._trial_at_view_row(index.row())
        if trial is None:
            return
        menu = QMenu(self._table)
        action = QAction(
            qta.icon("mdi.play-circle-outline", color=colors.accent_primary),
            "Replay this trial as Backtest",
            menu,
        )
        action.triggered.connect(lambda *_: self.replayRequested.emit(trial))
        menu.addAction(action)
        # Optional: stash the params on the clipboard so the user can
        # paste them into a manual backtest.
        copy_action = QAction(
            qta.icon("mdi.content-copy", color=colors.text_secondary),
            "Copy params to clipboard",
            menu,
        )
        copy_action.triggered.connect(lambda *_, t=trial: self._copy_params_to_clipboard(t))
        menu.addAction(copy_action)
        self._exec_context_menu(menu, self._table.viewport().mapToGlobal(pos))

    def _exec_context_menu(self, menu: QMenu, global_pos: QPoint) -> None:
        # Indirection so tests can stub out the modal exec — PySide6's
        # C++ slot bypasses Python attribute lookup, so patching
        # QMenu.exec on the class has no effect on instance calls.
        menu.exec(global_pos)

    def _copy_params_to_clipboard(self, trial: Trial) -> None:
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

        clipboard = QApplication.clipboard()
        text = ", ".join(f"{k}={v}" for k, v in trial.params.items())
        clipboard.setText(text)

    def _on_replay_best_clicked(self) -> None:
        """Replay the trial with the highest objective value seen so far.

        Same handler shape as the context-menu action so the host
        treats both paths identically.
        """
        best = self._best_trial()
        if best is not None:
            self.replayRequested.emit(best)

    def _trial_at_view_row(self, view_row: int) -> Trial | None:
        """Map a (possibly sorted) view row back to the underlying Trial.

        The QTableView sorts the model in-place via QSortFilterProxy-
        like behaviour through QStandardItemModel's column sort, which
        means index.row() in a clicked signal points at the model row
        as the table CURRENTLY sees it — but our self._trials list is
        ordered by completion. We stash the trial_number in column 0's
        UserRole so we can map back regardless of sort state.
        """
        if not (0 <= view_row < self._table_model.rowCount()):
            return None
        item = self._table_model.item(view_row, 0)
        trial_no = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(trial_no, int):
            return None
        for trial in self._trials:
            if trial.trial_number == trial_no:
                return trial
        return None

    def _best_trial(self) -> Trial | None:
        """Return the trial whose objective value is highest.

        Trials without a finite objective are ignored. If no trial has
        a finite objective yet (all None / NaN), returns None.
        """
        best: Trial | None = None
        best_value: float | None = None
        for trial in self._trials:
            ov = trial.objective_value
            if ov is None:
                continue
            if best_value is None or ov > best_value:
                best = trial
                best_value = ov
        return best

    @property
    def _best_row(self) -> int:
        """Current model row of the best trial — derived from
        ``_best_trial_number`` so it stays correct across auto-sort.
        Returns -1 when there's no best yet (or the trial isn't in the
        table for some reason)."""
        if self._best_trial_number is None:
            return -1
        return self._row_of_trial(self._best_trial_number)

    def _row_of_trial(self, trial_number: int) -> int:
        """Linear scan over the table model to find ``trial_number``.
        Column 0 carries the trial-number under UserRole."""
        for r in range(self._table_model.rowCount()):
            item = self._table_model.item(r, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == trial_number:
                return r
        return -1

    def _maybe_update_best(self, trial: Trial) -> None:
        """If ``trial`` beats the current best, repaint the highlight.

        Highlight is a translucent accent-primary background; we tint
        every cell in the row so sort-order doesn't strand the colour
        on the wrong column. Brushes live on QStandardItem instances,
        which move with the items during sortByColumn, so the
        highlight stays on the right trial automatically — we just
        need to clear the previous best.
        """
        ov = trial.objective_value
        if ov is None:
            return
        if self._best_objective is not None and ov <= self._best_objective:
            return
        # Clear previous best row's tint, if it still exists in the table.
        old_row = self._best_row
        if old_row >= 0:
            self._set_row_highlight(old_row, highlighted=False)
        new_row = self._row_of_trial(trial.trial_number)
        if new_row >= 0:
            self._set_row_highlight(new_row, highlighted=True)
        self._best_trial_number = trial.trial_number
        self._best_objective = ov
        self._replay_best_btn.setEnabled(True)

    def _set_row_highlight(self, row: int, *, highlighted: bool) -> None:
        """Tint or clear the background of every cell in ``row``."""
        # ~60-alpha tint of accent_primary so the row reads as "selected"
        # without obscuring text on a dark bg.
        if highlighted:
            tint = QColor(colors.accent_primary)
            tint.setAlpha(60)
            brush: QBrush | None = QBrush(tint)
        else:
            brush = None
        for col in range(self._table_model.columnCount()):
            item = self._table_model.item(row, col)
            if brush is not None:
                item.setBackground(brush)
            else:
                # Restore default background by clearing the role.
                item.setData(None, Qt.ItemDataRole.BackgroundRole)

    def _update_cache_hit_rate_from_trials(self) -> None:
        """Derive cache-hit-rate from the local trial list.

        Until Stream 3 wires an explicit signal, we count statuses on
        the trials we have. ``cached`` trials count as hits; everything
        else (completed/failed) counts as a non-hit. Cheap (we own the
        list anyway).
        """
        total = len(self._trials)
        if total == 0:
            self._cache_label.setText("Cache: —")
            return
        hits = sum(1 for t in self._trials if t.status == "cached")
        self.set_cache_hit_rate(hits, total)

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

    def _refresh_dashboard_btn(self) -> None:
        is_bayesian = self._current_method() is OptimizerMethod.BAYESIAN
        persist = self._persist_cb.isChecked()
        ready_state = self._state in (
            OptimizerTabState.RUNNING,
            OptimizerTabState.DONE,
            OptimizerTabState.STOPPING,
        )
        self._dashboard_btn.setEnabled(is_bayesian and persist and ready_state)

    def _reevaluate_runnability(self, *_args: Any) -> None:
        """Re-gate the Run button based on range validity + Grid size.

        Disable reasons (in priority order):
        1. The tab is in a non-IDLE state (Running / Stopping / etc.).
        2. No strategy picked yet (no rows in the range editor).
        3. No Variable params (Grid would do 1 trial; Bayesian / Random
           would have no search space at all).
        4. A range row is invalid (step / bounds violation).
        5. Method is GRID and the Cartesian product exceeds
           ``_GRID_MAX_TRIALS``.

        We set a tooltip explaining the block so the user doesn't have
        to guess. The IDLE-state path clears the tooltip.
        """
        # Skip while a run is in flight — set_state already locked the
        # button down, and we don't want to spuriously re-enable it.
        if self._state in (OptimizerTabState.RUNNING, OptimizerTabState.STOPPING):
            return
        # No strategy → no rows. Disabled with a hint.
        if not self._range_editor._rows:
            self._run_btn.setEnabled(False)
            self._run_btn.setToolTip("Pick a strategy to configure parameter ranges.")
            return
        # No Variable params → nothing to sweep.
        if not self._range_editor.variable_param_names():
            self._run_btn.setEnabled(False)
            self._run_btn.setToolTip(
                "Check 'Variable' on at least one parameter to define a search space."
            )
            return
        # Invalid range row → disabled with a per-row tooltip.
        if not self._range_editor.is_valid():
            bad = self._range_editor.first_invalid_param_name()
            self._run_btn.setEnabled(False)
            self._run_btn.setToolTip(
                f"Parameter '{bad}' has an invalid range "
                "(step must be > 0; low/high must stay within the descriptor)."
            )
            return
        # Grid hard cap: build_search_space to count grid points. We
        # silently catch validator errors here — those are caught above
        # via is_valid(), this is a belt-and-suspenders.
        if self._current_method() is OptimizerMethod.GRID:
            try:
                size = self._range_editor.build_search_space().size()
            except (ValueError, KeyError, RuntimeError):
                size = None
            if size is not None and size > _GRID_MAX_TRIALS:
                self._run_btn.setEnabled(False)
                self._run_btn.setToolTip(
                    f"Grid would produce {size:,} trials (cap "
                    f"{_GRID_MAX_TRIALS:,}). Switch to Bayesian or narrow ranges."
                )
                return
        # All good.
        self._run_btn.setEnabled(True)
        self._run_btn.setToolTip("")

    # ─── sort + export helpers ──────────────────────────────────────

    _OBJECTIVE_COL = 2  # Index of the "Objective" column in _TABLE_COLUMNS.

    def _sort_by_objective_desc(self) -> None:
        """Programmatic sort. Guards the sortIndicatorChanged callback
        so our own call doesn't flip the manual-sort flag."""
        self._sorting_programmatically = True
        try:
            self._table.sortByColumn(self._OBJECTIVE_COL, Qt.SortOrder.DescendingOrder)
        finally:
            self._sorting_programmatically = False

    def _on_sort_indicator_changed(self, _col: int, _order: Qt.SortOrder) -> None:
        if self._sorting_programmatically:
            return
        self._manual_sort_active = True
        self._manual_sort_label.setVisible(True)
        self._reset_sort_btn.setEnabled(True)

    def _reset_sort_to_objective(self) -> None:
        self._manual_sort_active = False
        self._manual_sort_label.setVisible(False)
        self._reset_sort_btn.setEnabled(False)
        self._sort_by_objective_desc()

    def _on_export_csv_clicked(self) -> None:
        if not self._trials:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export trials to CSV", "optimizer_trials.csv", "CSV (*.csv)"
        )
        if not path:
            return
        # Collect the union of param names across all trials so the
        # CSV has stable columns even if some trials lack a param.
        param_names: list[str] = []
        seen: set[str] = set()
        for tr in self._trials:
            for k in tr.params:
                if k not in seen:
                    seen.add(k)
                    param_names.append(k)
        headers = [
            "trial_number",
            "status",
            "objective_value",
            "sharpe",
            "pnl",
            "max_drawdown",
            "num_trades",
            "win_rate",
            "duration_ms",
            *(f"param_{n}" for n in param_names),
        ]
        import csv  # noqa: PLC0415 — std-lib, lazy to keep import block clean.
        from pathlib import Path  # noqa: PLC0415

        # Iterate in current table-view order so the CSV matches what
        # the user sees on screen (auto-sort or manual sort).
        trials_by_number = {t.trial_number: t for t in self._trials}
        ordered_trials: list[Trial] = []
        for r in range(self._table_model.rowCount()):
            item = self._table_model.item(r, 0)
            n = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(n, int) and n in trials_by_number:
                ordered_trials.append(trials_by_number[n])

        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(headers)
            for tr in ordered_trials:
                m = tr.metrics or {}
                final_cash = m.get("final_cash")
                pnl = (final_cash - 100_000.0) if final_cash is not None else None
                row = [
                    tr.trial_number,
                    tr.status,
                    tr.objective_value if tr.objective_value is not None else "",
                    m.get("sharpe", ""),
                    pnl if pnl is not None else "",
                    m.get("max_drawdown", ""),
                    m.get("num_trades", ""),
                    m.get("win_rate", ""),
                    m.get("duration_ms", ""),
                    *(tr.params.get(n, "") for n in param_names),
                ]
                writer.writerow(row)

    def _append_row(self, trial: Trial) -> int:
        """Append the trial as a new row; return the row index.

        Each numeric column stores its float value under
        ``Qt.ItemDataRole.UserRole`` so the table's built-in sort
        compares values, not strings — which means clicking the Sharpe
        header sorts numerically (and ``"—"`` displayed cells sit at
        the bottom for ascending / top for descending, both visually
        plausible).
        """
        m = trial.metrics or {}
        objective_str = f"{trial.objective_value:.4f}" if trial.objective_value is not None else "—"
        duration_ms = m.get("duration_ms")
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

        sharpe = m.get("sharpe")
        final_cash = m.get("final_cash")
        pnl = (final_cash - 100_000.0) if final_cash is not None else None
        max_dd = m.get("max_drawdown")
        win_rate_v = m.get("win_rate")
        num_trades = m.get("num_trades")

        items = [
            QStandardItem(str(trial.trial_number)),
            QStandardItem(status_glyph),
            QStandardItem(objective_str),
            QStandardItem(_fmt_float(sharpe, decimals=3)),
            QStandardItem(_fmt_signed(pnl, decimals=2)),
            QStandardItem(_fmt_float(max_dd, decimals=2)),
            QStandardItem(_fmt_int(num_trades)),
            QStandardItem(_fmt_percent(win_rate_v)),
            QStandardItem(duration_str),
            QStandardItem(params_str),
        ]
        # Status column gets a qtawesome cache icon when the trial was
        # served from the optimizer cache; that single glyph next to
        # the "cached" word makes the row scannable in a 200-trial
        # table without highlighting every text label.
        if trial.status == "cached":
            items[1].setIcon(self._cache_icon)

        # Numeric sort keys: store the raw float under UserRole so the
        # QTableView's built-in sort uses the value, not the formatted
        # string (where "-1234.50" sorts as text would mis-rank).
        items[0].setData(trial.trial_number, Qt.ItemDataRole.UserRole)
        items[1].setData(status_glyph, Qt.ItemDataRole.UserRole)
        items[9].setData(params_str, Qt.ItemDataRole.UserRole)
        numeric = (trial.objective_value, sharpe, pnl, max_dd, num_trades, win_rate_v, duration_ms)
        for column, value in enumerate(numeric, start=2):
            key = float("-inf") if value is None else float(value)
            items[column].setData(key, Qt.ItemDataRole.UserRole)
        self._table_model.appendRow(items)
        return self._table_model.rowCount() - 1


def _format_seconds(s: int) -> str:
    """Render a seconds count as ``mm:ss`` or ``hh:mm:ss``."""
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{m:02d}:{sec:02d}"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{sec:02d}"


def _fmt_float(value: float | None, *, decimals: int) -> str:
    """Render a float for display, falling back to em-dash for None."""
    if value is None:
        return "—"
    return f"{value:.{decimals}f}"


def _fmt_signed(value: float | None, *, decimals: int) -> str:
    """Like _fmt_float but with explicit sign on non-negative numbers.

    Used for P&L so the user instantly spots loss-runs in the table.
    """
    if value is None:
        return "—"
    return f"{value:+.{decimals}f}"


def _fmt_int(value: float | None) -> str:
    """Render a float as an integer (Trade-Count column).

    Trade counts come in as floats because the runner's metrics dict
    is ``dict[str, float | None]``. We truncate rather than round —
    fractional trades don't exist; if we ever see one, the truncate
    surfaces the bug instead of hiding it as 7.0 → 7.
    """
    if value is None:
        return "—"
    return str(int(value))


def _fmt_percent(value: float | None) -> str:
    """Render a 0..1 win-rate as a percent with one decimal."""
    if value is None:
        return "—"
    return f"{value * 100.0:.1f}%"


def _estimate_run_seconds(
    *,
    n_trials: int,
    start: datetime,
    end: datetime,
    workers: int,
) -> int:
    """Conservative pre-run wall-clock estimate.

    Per-trial cost scales with the bar count; assuming 1-minute bars
    on weekdays gives roughly ``hours * 60 * 5 / 7`` callable bars
    per day. Workers parallelise the trial budget, so we divide by
    workers (clamped to 1). The estimate is intentionally generous —
    we ask the user to confirm if it exceeds the threshold; getting a
    "false positive" confirmation is cheap, missing a long run isn't.

    Caveat: we model bars-per-day at 1-minute granularity, but the
    engine iterates at 1-second atoms. Both costs cancel in the
    constant; this heuristic is a sanity-warning, not a forecast.
    """
    span_seconds = max((end - start).total_seconds(), 0.0)
    # Approximate trading bars: 1-minute granularity, 24/5 markets.
    # `bars per trial` ~= span_minutes (x 5/7 weekday discount).
    bars_per_trial = (span_seconds / 60.0) * (5.0 / 7.0)
    total_bars = bars_per_trial * n_trials / max(workers, 1)
    seconds = total_bars / 1000.0 * (_PRE_RUN_SECONDS_PER_TRIAL_PER_KBAR * 1000.0)
    return int(seconds)
