"""Tests for `OptimizerTab`.

The tab orchestrates several sub-widgets but does no I/O. Tests
exercise:

* Strategy picker triggers RangeEditor rebuild (cf. plan adjustment:
  picking a new strategy must regenerate the param-range UI).
* Run-button validation: missing strategy / missing symbol / inverted
  date range / invalid ranges each route through the FAILED state
  with a descriptive message, NOT crash.
* Valid Run-click emits OptimizerRunRequested with a fully populated
  ``OptimizerRunRequest`` payload (the snapshot the host needs).
* Stop-click switches to STOPPING + emits ``optimizerStopRequested``;
  the in-flight counter feeds the button label.
* Trial-row population and ETA update.
* Cached trials surface a glyph in the Status column.
* Heatmap activates / deactivates based on Variable-param count.
* Dashboard button enabled only for Bayesian + persist + RUNNING/DONE.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QDateTime, QModelIndex, QPoint, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from tradeview.data.types import Bar, Timeframe
from tradeview.gui.widgets.optimizer_tab import (
    OptimizerMethod,
    OptimizerRunRequest,
    OptimizerTab,
    OptimizerTabState,
)
from tradeview.optimization.params import FloatParam, IntParam
from tradeview.optimization.trial import Trial
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


class _SmaCrossover(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)
    fast = IntParam(default=10, low=2, high=50, step=1)
    slow = IntParam(default=30, low=5, high=200, step=1)
    threshold = FloatParam(default=0.5, low=0.0, high=1.0, step=0.05)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:  # pragma: no cover
        pass


class _NoParams(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:  # pragma: no cover
        pass


def _build_tab(qapp: QApplication) -> OptimizerTab:
    tab = OptimizerTab()
    tab.set_strategies({"SmaCrossover": _SmaCrossover, "NoParams": _NoParams})
    tab.set_symbols(["NQ_100", "EUR_USD"])
    return tab


# ─── construction ──────────────────────────────────────────────────────────


def test_tab_initialises_in_idle_state(qapp: QApplication) -> None:
    tab = OptimizerTab()
    assert tab._state is OptimizerTabState.IDLE
    # Run is gated until a strategy is picked and a Variable param is
    # set; the empty initial state legitimately disables it.
    assert not tab._run_btn.isEnabled()
    assert "strategy" in tab._run_btn.toolTip().lower()
    assert not tab._stop_btn.isEnabled()


def test_set_strategies_populates_combo_and_rebuilds_range_editor(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    assert tab._strategy_combo.count() == 2
    # Picking SmaCrossover should produce three RangeEditor rows.
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    assert set(tab._range_editor._rows) == {"fast", "slow", "threshold"}


def test_strategy_change_replaces_range_editor_rows(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    assert tab._range_editor._rows  # populated
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("NoParams"))
    # NoParams declares zero params -- editor stays empty.
    assert tab._range_editor._rows == {}


# ─── run-button validation ─────────────────────────────────────────────────


def test_run_without_strategy_fails_with_message(qapp: QApplication) -> None:
    tab = OptimizerTab()
    fired: list[Any] = []
    tab.optimizerRunRequested.connect(fired.append)
    tab._on_run_clicked()
    assert tab._state is OptimizerTabState.FAILED
    assert fired == []


def test_run_without_symbol_fails(qapp: QApplication) -> None:
    tab = OptimizerTab()
    tab.set_strategies({"SmaCrossover": _SmaCrossover})
    # set_symbols not called -- combo is empty.
    fired: list[Any] = []
    tab.optimizerRunRequested.connect(fired.append)
    tab._on_run_clicked()
    assert tab._state is OptimizerTabState.FAILED
    assert fired == []


def test_run_with_inverted_dates_fails(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    # End before start.
    later = QDateTime.fromString("2026-01-10T00:00:00", Qt.DateFormat.ISODate)
    earlier = QDateTime.fromString("2026-01-01T00:00:00", Qt.DateFormat.ISODate)
    tab._start_edit.setDateTime(later)
    tab._end_edit.setDateTime(earlier)
    fired: list[Any] = []
    tab.optimizerRunRequested.connect(fired.append)
    tab._on_run_clicked()
    assert tab._state is OptimizerTabState.FAILED
    assert fired == []


def test_run_with_valid_inputs_emits_request(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab._symbol_combo.setCurrentIndex(0)
    # Default method is Bayesian; explicit Grid to keep the
    # variable-param-names assertion meaningful.
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.GRID))
    # Opt-in to Variable for "fast" (default is Fixed). Narrow the
    # range so the Grid hard-cap doesn't fire.
    fast_row = tab._range_editor._rows["fast"]
    fast_row._variable_cb.setChecked(True)
    fast_row._int_low.setValue(10)
    fast_row._int_high.setValue(15)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=7)
    tab._start_edit.setDateTime(
        QDateTime.fromString(start.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)
    )
    tab._end_edit.setDateTime(
        QDateTime.fromString(end.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)
    )
    fired: list[OptimizerRunRequest] = []
    tab.optimizerRunRequested.connect(fired.append)
    # The post-Wave-2 long-run confirmation dialog can trip for any
    # non-trivial grid; auto-accept so this test focuses on the
    # request payload, not the dialog (covered separately).
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        tab._on_run_clicked()
    assert len(fired) == 1
    req = fired[0]
    assert req.strategy_cls is _SmaCrossover
    assert req.symbol == "NQ_100"
    assert req.method is OptimizerMethod.GRID
    assert req.n_workers >= 1
    assert "fast" in req.variable_param_names


# ─── stop semantics ────────────────────────────────────────────────────────


def test_stop_click_switches_to_stopping_and_emits(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab.set_state(OptimizerTabState.RUNNING)
    fired: list[None] = []
    tab.optimizerStopRequested.connect(lambda: fired.append(None))
    tab._on_stop_clicked()
    assert tab._state is OptimizerTabState.STOPPING
    assert len(fired) == 1


def test_in_flight_counter_drives_stop_button_label(qapp: QApplication) -> None:
    """Plan adjustment: while Stopping, the button text shows
    '(N in flight)' and the count decrements as workers finish."""
    tab = _build_tab(qapp)
    tab.set_state(OptimizerTabState.RUNNING)
    tab.increment_in_flight(4)
    tab.set_state(OptimizerTabState.STOPPING)
    assert "4 in flight" in tab._stop_btn.text()
    tab.increment_in_flight(-1)
    assert "3 in flight" in tab._stop_btn.text()


# ─── trial table + ETA ─────────────────────────────────────────────────────


def _trial(num: int, *, x: int, y: int, value: float, status: str = "completed") -> Trial:
    return Trial(
        trial_number=num,
        params={"fast": x, "slow": y},
        cache_key=f"key-{num}",
        status=status,  # type: ignore[arg-type]
        metrics={"duration_ms": 12.0},
        objective_value=value,
    )


def test_add_trial_appends_row_to_table(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=5)
    tab.add_trial(_trial(0, x=10, y=30, value=1.5))
    assert tab._table_model.rowCount() == 1


def test_cached_trial_status_glyph(qapp: QApplication) -> None:
    """Cached trials must surface a distinctive Status-column value so
    the user can spot them at a glance before clicking 'Show in Replay'."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=5)
    tab.add_trial(_trial(0, x=10, y=30, value=1.0, status="cached"))
    # Row 0, column 1 ("Status") must contain "cached" in its text.
    status_item = tab._table_model.item(0, 1)
    assert status_item is not None
    assert "cached" in status_item.text().lower()


def test_eta_status_label_updates_with_trials(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=4)
    tab.add_trial(_trial(0, x=10, y=30, value=1.0))
    # Some "N/Total done" + ETA fragment in the label after the first trial.
    text = tab._status_label.text()
    assert "1/4" in text


def test_double_click_emits_replay_requested(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    trial = _trial(0, x=10, y=30, value=1.0)
    tab.add_trial(trial)
    fired: list[Trial] = []
    tab.replayRequested.connect(fired.append)
    # Simulate the double-click signal via the slot directly; the
    # QModelIndex we hand in is the row's index.
    idx = tab._table_model.index(0, 0)
    tab._on_row_double_clicked(idx)
    assert len(fired) == 1
    assert fired[0] is trial


# ─── dashboard button ──────────────────────────────────────────────────────


def test_dashboard_button_disabled_for_grid_method(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    # Force Grid (default is now Bayesian). Persist checked or not —
    # dashboard button stays disabled for non-Bayesian methods.
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.GRID))
    tab._persist_cb.setChecked(True)
    tab.set_state(OptimizerTabState.RUNNING)
    assert not tab._dashboard_btn.isEnabled()


def test_dashboard_button_disabled_for_bayesian_without_persist(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.BAYESIAN))
    tab._persist_cb.setChecked(False)
    tab.set_state(OptimizerTabState.RUNNING)
    assert not tab._dashboard_btn.isEnabled()


def test_dashboard_button_enabled_for_bayesian_with_persist_and_running(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.BAYESIAN))
    tab._persist_cb.setChecked(True)
    tab.set_state(OptimizerTabState.RUNNING)
    assert tab._dashboard_btn.isEnabled()


def test_dashboard_button_idle_state_disables_even_with_bayesian_persist(
    qapp: QApplication,
) -> None:
    """Pre-run idle state -- nothing to show in the dashboard yet."""
    tab = _build_tab(qapp)
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.BAYESIAN))
    tab._persist_cb.setChecked(True)
    assert not tab._dashboard_btn.isEnabled()


# ─── heatmap ───────────────────────────────────────────────────────────────


def test_heatmap_renders_when_two_variables(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    # Default is FIXED — opt-in to Variable on the two we want plotted.
    tab._range_editor._rows["fast"]._variable_cb.setChecked(True)
    tab._range_editor._rows["slow"]._variable_cb.setChecked(True)
    tab.reset_for_new_run(n_planned_trials=4)
    for i, (x, y) in enumerate([(5, 10), (5, 20), (10, 10), (10, 20)]):
        tab.add_trial(_trial(i, x=x, y=y, value=float(i)))
    # Plot page should now be visible (index 0).
    assert tab._heatmap._stack.currentIndex() == 0


def test_heatmap_unavailable_when_three_variables(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    # All three rows Variable — heatmap only renders for exactly 2.
    for name in ("fast", "slow", "threshold"):
        tab._range_editor._rows[name]._variable_cb.setChecked(True)
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_trial(0, x=5, y=10, value=1.0))
    # Hint page visible (index 1).
    assert tab._heatmap._stack.currentIndex() == 1


# ─── sortable columns ──────────────────────────────────────────────────────


def _full_trial(
    num: int,
    *,
    x: int,
    y: int,
    value: float,
    sharpe: float | None = None,
    final_cash: float | None = None,
    max_drawdown: float | None = None,
    num_trades: float | None = None,
    win_rate: float | None = None,
    duration_ms: float = 12.0,
    status: str = "completed",
) -> Trial:
    """Trial factory carrying the full Phase-5b metrics dict.

    Mirrors what the runner reports so the table sees realistic data
    in the extended columns (Sharpe, P&L, Max DD, Trades, Win Rate).
    """
    return Trial(
        trial_number=num,
        params={"fast": x, "slow": y},
        cache_key=f"key-{num}",
        status=status,  # type: ignore[arg-type]
        metrics={
            "duration_ms": duration_ms,
            "sharpe": sharpe,
            "final_cash": final_cash,
            "max_drawdown": max_drawdown,
            "num_trades": num_trades,
            "win_rate": win_rate,
        },
        objective_value=value,
    )


def test_optimizer_tab_columns_sortable(qapp: QApplication) -> None:
    """Sorting by Sharpe (column index 3) compares the raw float, not
    the display text. We feed three trials with distinct Sharpe values
    and assert ascending sort produces them in the right order.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=3)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0, sharpe=2.5))
    tab.add_trial(_full_trial(1, x=5, y=20, value=2.0, sharpe=0.1))
    tab.add_trial(_full_trial(2, x=10, y=30, value=3.0, sharpe=1.7))
    # Sort by "Sharpe" column index = 3, ascending.
    tab._table.sortByColumn(3, Qt.SortOrder.AscendingOrder)
    # After sort: ascending Sharpe → 0.1, 1.7, 2.5  (trial numbers 1, 2, 0).
    sorted_trial_nums = [
        tab._table_model.item(row, 0).data(Qt.ItemDataRole.UserRole)
        for row in range(tab._table_model.rowCount())
    ]
    assert sorted_trial_nums == [1, 2, 0]


# ─── cache icon ────────────────────────────────────────────────────────────


def test_cache_icon_appears_on_cached_trial(qapp: QApplication) -> None:
    """Cached trials get a qtawesome database glyph in the Status column,
    in addition to the "cached" word. Non-cached trials don't.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_full_trial(0, x=10, y=30, value=1.0, status="completed"))
    tab.add_trial(_full_trial(1, x=10, y=30, value=1.0, status="cached"))
    completed_item = tab._table_model.item(0, 1)
    cached_item = tab._table_model.item(1, 1)
    assert completed_item is not None and cached_item is not None
    # The QIcon class compares falsy when default-constructed (no
    # pixmap). isNull() differentiates "no icon" from "set icon".
    assert completed_item.icon().isNull()
    assert not cached_item.icon().isNull()


# ─── best-row highlight ───────────────────────────────────────────────────


def test_best_row_highlight_updates_on_new_best(qapp: QApplication) -> None:
    """First trial gets the highlight; a second trial with a higher
    objective takes the highlight and auto-sort moves it to row 0.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0))
    # Single row: best is row 0 and its trial_number is 0.
    assert tab._best_trial_number == 0
    assert tab._best_row == 0
    initial_objective = tab._best_objective
    tab.add_trial(_full_trial(1, x=5, y=20, value=2.5))
    # Trial 1 wins on objective and auto-sort DESC puts it at row 0.
    assert tab._best_trial_number == 1
    assert tab._best_row == 0
    assert tab._best_objective is not None
    assert initial_objective is not None
    assert tab._best_objective > initial_objective
    # Row-0 (the best, trial 1) is highlighted; row-1 (trial 0) is cleared.
    row0_brush = tab._table_model.item(0, 0).data(Qt.ItemDataRole.BackgroundRole)
    row1_brush = tab._table_model.item(1, 0).data(Qt.ItemDataRole.BackgroundRole)
    assert row0_brush is not None
    assert row1_brush is None


def test_best_row_clears_on_reset_for_new_run(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=1)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0))
    assert tab._best_trial_number == 0
    tab.reset_for_new_run(n_planned_trials=1)
    assert tab._best_trial_number is None
    assert tab._best_row == -1
    assert tab._best_objective is None
    assert not tab._replay_best_btn.isEnabled()


# ─── replay-best button ────────────────────────────────────────────────────


def test_replay_best_button_enabled_after_first_trial(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    assert not tab._replay_best_btn.isEnabled()
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0))
    assert tab._replay_best_btn.isEnabled()


def test_replay_best_button_emits_replay_for_best_trial(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    t0 = _full_trial(0, x=5, y=10, value=1.0)
    t1 = _full_trial(1, x=5, y=20, value=2.5)
    tab.add_trial(t0)
    tab.add_trial(t1)
    fired: list[Trial] = []
    tab.replayRequested.connect(fired.append)
    tab._on_replay_best_clicked()
    assert len(fired) == 1
    assert fired[0] is t1


def test_replay_best_skipped_when_no_finite_objective(qapp: QApplication) -> None:
    """All-None-objective trials shouldn't enable the button; clicking
    the handler manually must be a no-op rather than fire with None.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=1)
    # Trial with no objective_value.
    failed_trial = Trial(
        trial_number=0,
        params={"fast": 5, "slow": 10},
        cache_key="k",
        status="failed",
        metrics={},
        objective_value=None,
    )
    tab.add_trial(failed_trial)
    assert not tab._replay_best_btn.isEnabled()
    fired: list[Trial] = []
    tab.replayRequested.connect(fired.append)
    tab._on_replay_best_clicked()
    assert fired == []


# ─── right-click context menu ──────────────────────────────────────────────


def test_context_menu_replay_emits_replay_requested(qapp: QApplication) -> None:
    """Right-click on a trial row + select "Replay this trial" must
    emit replayRequested. We invoke the action's triggered() directly
    instead of building a real QContextMenuEvent (which Qt's offscreen
    platform doesn't fully simulate).
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=1)
    trial = _full_trial(0, x=5, y=10, value=1.0)
    tab.add_trial(trial)
    fired: list[Trial] = []
    tab.replayRequested.connect(fired.append)

    # Stub the patchable exec helper so the menu doesn't actually pop
    # up; capture the menu so we can trigger the first action manually.
    captured: dict[str, Any] = {}

    def fake_exec(menu: Any, _global_pos: Any) -> None:
        captured["menu"] = menu

    tab._exec_context_menu = fake_exec  # type: ignore[method-assign,assignment]
    # indexAt returns the index for the data point at the given
    # viewport pos; we mock it directly to return row 0.
    idx = tab._table_model.index(0, 0)
    tab._table.indexAt = MagicMock(return_value=idx)  # type: ignore[method-assign]
    tab._show_table_context_menu(QPoint(5, 5))

    menu = captured.get("menu")
    assert menu is not None
    actions = list(menu.actions())
    assert len(actions) >= 1
    actions[0].trigger()
    assert len(fired) == 1
    assert fired[0] is trial


def test_context_menu_skips_invalid_index(qapp: QApplication) -> None:
    """Right-click on an empty row produces no menu (and no crash)."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=1)
    # Don't add any trials; indexAt for any point will be invalid.
    fired: list[Trial] = []
    tab.replayRequested.connect(fired.append)
    tab._table.indexAt = MagicMock(return_value=QModelIndex())  # type: ignore[method-assign]
    tab._show_table_context_menu(QPoint(5, 5))
    assert fired == []


# ─── long-run confirmation dialog ──────────────────────────────────────────


def test_long_run_confirmation_dialog(qapp: QApplication) -> None:
    """A large trial budget over a large span exceeds the threshold,
    so the run gate pops a QMessageBox.question. If the user answers
    No, no run is fired and the tab goes back to IDLE.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab._symbol_combo.setCurrentIndex(0)
    # 365 days x 50000 trials is well beyond the 5-minute threshold.
    tab._trials_spin.setValue(50_000)
    start = datetime(2025, 1, 1, tzinfo=UTC)
    end = datetime(2025, 12, 31, tzinfo=UTC)
    tab._start_edit.setDateTime(
        QDateTime.fromString(start.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)
    )
    tab._end_edit.setDateTime(
        QDateTime.fromString(end.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)
    )
    # User says No.
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.RANDOM))
    fired: list[OptimizerRunRequest] = []
    tab.optimizerRunRequested.connect(fired.append)
    with patch.object(
        QMessageBox,
        "question",
        return_value=QMessageBox.StandardButton.No,
    ) as mocked:
        tab._on_run_clicked()
        assert mocked.called
    assert fired == []
    assert tab._state is OptimizerTabState.IDLE
    assert "cancelled" in tab._status_label.text().lower()


def test_long_run_confirmation_yes_proceeds(qapp: QApplication) -> None:
    """Same setup as above but user says Yes → request is emitted."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab._symbol_combo.setCurrentIndex(0)
    tab._trials_spin.setValue(50_000)
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.RANDOM))
    start = datetime(2025, 1, 1, tzinfo=UTC)
    end = datetime(2025, 12, 31, tzinfo=UTC)
    tab._start_edit.setDateTime(
        QDateTime.fromString(start.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)
    )
    tab._end_edit.setDateTime(
        QDateTime.fromString(end.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)
    )
    fired: list[OptimizerRunRequest] = []
    tab.optimizerRunRequested.connect(fired.append)
    with patch.object(
        QMessageBox,
        "question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        tab._on_run_clicked()
    assert len(fired) == 1


# ─── ETA updates ───────────────────────────────────────────────────────────


def test_eta_updates_from_avg_trial_duration(qapp: QApplication) -> None:
    """After feeding three trials with known timing, the status label
    shows a progress fragment ("N/Total done") plus an ETA value.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=6)
    # Slide the run-start backwards so that elapsed time is deterministic
    # for the assertion: 30 s elapsed / 3 trials = 10 s per trial,
    # 3 remaining ⇒ ETA ≈ 30 s.
    tab._run_start_time = datetime.now(UTC) - timedelta(seconds=30)
    for i in range(3):
        tab.add_trial(_full_trial(i, x=5, y=10, value=float(i)))
    text = tab._status_label.text()
    assert "3/6" in text
    # ETA fragment includes "ETA" + "00:" prefix (less than 1h).
    assert "ETA" in text
    assert "00:" in text


# ─── heatmap smoke ─────────────────────────────────────────────────────────


def test_heatmap_renders_2var_sweep(qapp: QApplication) -> None:
    """Drive a synthetic 2-var sweep through the tab; the heatmap pane
    must switch to the plot page (index 0) and accept the trial data.
    """
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    # Default is FIXED — opt-in to Variable on fast + slow only.
    tab._range_editor._rows["fast"]._variable_cb.setChecked(True)
    tab._range_editor._rows["slow"]._variable_cb.setChecked(True)
    tab.reset_for_new_run(n_planned_trials=4)
    grid = [(5, 10, 0.5), (5, 20, 1.0), (10, 10, 1.5), (10, 20, 2.0)]
    for i, (x, y, v) in enumerate(grid):
        tab.add_trial(_full_trial(i, x=x, y=y, value=v))
    # Heatmap must end up on the plot page.
    assert tab._heatmap._stack.currentIndex() == 0
    # And it must have an image item or scatter created.
    has_data = tab._heatmap._image is not None or len(tab._heatmap._plot.listDataItems()) > 0
    assert has_data


# ─── cache-hit-rate label ─────────────────────────────────────────────────


def test_cache_hit_label_initial_is_dash(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    assert tab._cache_label.text() == "Cache: —"


def test_cache_hit_label_updates_from_trial_statuses(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=4)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0, status="cached"))
    tab.add_trial(_full_trial(1, x=5, y=20, value=1.0, status="completed"))
    tab.add_trial(_full_trial(2, x=10, y=20, value=1.0, status="cached"))
    text = tab._cache_label.text()
    assert "2" in text
    assert "3" in text
    assert "67" in text  # 2/3 = 66.67% → rounds to 67


def test_set_cache_hit_rate_explicit(qapp: QApplication) -> None:
    """The explicit setter handles the case where Stream 3 (perf)
    emits an authoritative hit-rate signal that the host forwards."""
    tab = _build_tab(qapp)
    tab.set_cache_hit_rate(4, 10)
    assert tab._cache_label.text() == "Cache: 4 / 10 (40%)"
    tab.reset_cache_hit_rate()
    assert tab._cache_label.text() == "Cache: —"
    # Zero-total → dash (avoid div-by-zero).
    tab.set_cache_hit_rate(0, 0)
    assert tab._cache_label.text() == "Cache: —"


# ─── auto-sort by objective + manual override ─────────────────────────────


def test_auto_sort_orders_by_objective_desc(qapp: QApplication) -> None:
    """After add_trial, trials are sorted by Objective DESC (best at top)."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=3)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.5))
    tab.add_trial(_full_trial(1, x=5, y=20, value=3.0))
    tab.add_trial(_full_trial(2, x=10, y=30, value=2.0))
    # Row 0 = best objective (trial 1, value 3.0).
    ordered = [
        tab._table_model.item(r, 0).data(Qt.ItemDataRole.UserRole)
        for r in range(tab._table_model.rowCount())
    ]
    assert ordered == [1, 2, 0]
    # Manual-sort indicator hidden (auto-sort still active). We use
    # isHidden() rather than isVisible() because in offscreen tests
    # the parent widget isn't shown, so isVisible() is always False
    # regardless of the explicit setVisible state.
    assert tab._manual_sort_label.isHidden()
    assert not tab._reset_sort_btn.isEnabled()


def test_manual_header_click_pauses_auto_sort(qapp: QApplication) -> None:
    """Clicking a column header sets the manual-sort flag and shows
    the indicator + reset button."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0))
    # Simulate a manual header click — sortByColumn fires the header
    # signal, and the _sorting_programmatically guard isn't set.
    tab._table.sortByColumn(3, Qt.SortOrder.AscendingOrder)  # Sharpe asc
    assert tab._manual_sort_active
    assert not tab._manual_sort_label.isHidden()
    assert tab._reset_sort_btn.isEnabled()
    # A new add_trial respects manual sort — no re-sort by Objective.
    tab.add_trial(_full_trial(1, x=5, y=20, value=5.0))
    # Trial 0 stays at row 0 (we sorted by Sharpe asc; both Sharpes None,
    # so order is insertion-stable).
    assert tab._manual_sort_active


def test_reset_to_objective_resumes_auto_sort(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0))
    tab._table.sortByColumn(3, Qt.SortOrder.AscendingOrder)
    assert tab._manual_sort_active
    tab._reset_sort_to_objective()
    assert not tab._manual_sort_active
    assert tab._manual_sort_label.isHidden()
    assert not tab._reset_sort_btn.isEnabled()


# ─── CSV export ───────────────────────────────────────────────────────────


def test_export_csv_button_disabled_until_first_trial(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=1)
    assert not tab._export_csv_btn.isEnabled()
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0))
    assert tab._export_csv_btn.isEnabled()


def test_export_csv_writes_all_trials_and_params(qapp: QApplication, tmp_path: Any) -> None:
    """User-facing flow: trials in the table → save dialog → CSV file
    with one header row + one row per trial including params."""
    import csv as _csv  # noqa: PLC0415

    from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415

    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_full_trial(0, x=5, y=10, value=1.0, sharpe=2.0, final_cash=110_000.0))
    tab.add_trial(_full_trial(1, x=8, y=12, value=2.0, sharpe=3.5, final_cash=115_000.0))
    out_file = tmp_path / "trials.csv"
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out_file), "CSV (*.csv)")):
        tab._on_export_csv_clicked()
    assert out_file.exists()
    with out_file.open(encoding="utf-8") as fh:
        rows = list(_csv.reader(fh))
    # Header + 2 trial rows.
    assert len(rows) == 3
    header = rows[0]
    assert "trial_number" in header
    assert "objective_value" in header
    assert "sharpe" in header
    assert "param_fast" in header
    assert "param_slow" in header
    # Trial 1 (value=2.0) is the best — auto-sort puts it at table row 0,
    # so it should be the first data row in the CSV.
    assert rows[1][header.index("trial_number")] == "1"
    assert rows[1][header.index("param_fast")] == "8"
    assert rows[2][header.index("trial_number")] == "0"


# ─── run-button gating (validity + grid cap) ──────────────────────────────


def test_run_button_disabled_until_strategy_picked(qapp: QApplication) -> None:
    """No strategy → no rows → Run disabled with a hint."""
    tab = OptimizerTab()
    assert not tab._run_btn.isEnabled()
    assert "strategy" in tab._run_btn.toolTip().lower()


def test_run_button_disabled_when_no_variable_param(qapp: QApplication) -> None:
    """Strategy picked but every row Fixed (the new default) → Run
    disabled because there's nothing to sweep."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    assert not tab._run_btn.isEnabled()
    assert "variable" in tab._run_btn.toolTip().lower()


def test_run_button_enabled_after_variable_opt_in(qapp: QApplication) -> None:
    """Checking Variable on one row with valid ranges enables Run."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab._range_editor._rows["fast"]._variable_cb.setChecked(True)
    assert tab._run_btn.isEnabled()
    assert tab._run_btn.toolTip() == ""


def test_run_button_disabled_when_range_invalid(qapp: QApplication) -> None:
    """Variable row with bounds outside the descriptor → Run disabled
    with a per-row tooltip naming the offending param."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    row = tab._range_editor._rows["fast"]
    row._variable_cb.setChecked(True)
    # Force an out-of-bounds low value via the spinbox API (bypass the
    # clamp so we exercise the validator).
    row._int_low.setMinimum(0)
    row._int_low.setValue(0)  # descriptor.low = 2
    assert not tab._run_btn.isEnabled()
    tt = tab._run_btn.toolTip().lower()
    assert "fast" in tt
    assert "invalid" in tt


def test_run_button_disabled_when_grid_exceeds_cap(qapp: QApplication) -> None:
    """Grid + huge Variable range → Run disabled with a count in the
    tooltip and a "switch to Bayesian" hint."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.GRID))
    # Set all three rows Variable; with descriptor defaults the
    # cartesian product blows past 10_000.
    for name in ("fast", "slow", "threshold"):
        tab._range_editor._rows[name]._variable_cb.setChecked(True)
    assert not tab._run_btn.isEnabled()
    tt = tab._run_btn.toolTip().lower()
    assert "grid" in tt
    assert "bayesian" in tt


def test_run_button_enabled_for_bayesian_even_with_huge_search_space(
    qapp: QApplication,
) -> None:
    """Bayesian / Random aren't gated by Grid cap — n_trials is the
    form input, not the cartesian product."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    tab._method_combo.setCurrentIndex(tab._method_combo.findData(OptimizerMethod.BAYESIAN))
    for name in ("fast", "slow", "threshold"):
        tab._range_editor._rows[name]._variable_cb.setChecked(True)
    assert tab._run_btn.isEnabled()


def test_default_method_is_bayesian(qapp: QApplication) -> None:
    """Primary use-case is intelligent 200-500-trial search; Grid is
    edge-case for 2-var heatmaps. The combo defaults accordingly."""
    tab = OptimizerTab()
    assert tab._current_method() is OptimizerMethod.BAYESIAN


def test_default_trials_is_300(qapp: QApplication) -> None:
    """Bayesian default budget: 300 trials. Match the primary
    use-case so the user can hit Run without re-typing the count."""
    tab = OptimizerTab()
    assert tab._trials_spin.value() == 300


def test_float_low_with_tiny_descriptor_low_survives_round_trip(
    qapp: QApplication,
) -> None:
    """Regression: pip_size has descriptor low=1e-5; the spinbox must
    NOT round it to 0.0. Default decimals must accommodate the low."""
    from tradeview.gui.widgets.range_editor import RangeEditor  # noqa: PLC0415

    class _PipParam(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M5,)
        pip_size = FloatParam(default=1.0, low=1e-5, high=10.0, step=1e-5)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:  # pragma: no cover
            pass

    editor = RangeEditor()
    editor.set_strategy(_PipParam)
    row = editor._rows["pip_size"]
    # The spinbox value should equal the descriptor low (within float
    # precision), not 0.0.
    assert row._float_low.value() > 0.0
    assert abs(row._float_low.value() - 1e-5) < 1e-6
