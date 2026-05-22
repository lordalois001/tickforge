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

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import QApplication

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
    assert tab._run_btn.isEnabled()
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
    # Default method is Grid; Persist checked or not -- button stays disabled.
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
    # Pin "threshold" so only fast + slow are variable.
    tab._range_editor._rows["threshold"]._variable_cb.setChecked(False)
    tab.reset_for_new_run(n_planned_trials=4)
    for i, (x, y) in enumerate([(5, 10), (5, 20), (10, 10), (10, 20)]):
        tab.add_trial(_trial(i, x=x, y=y, value=float(i)))
    # Plot page should now be visible (index 0).
    assert tab._heatmap._stack.currentIndex() == 0


def test_heatmap_unavailable_when_three_variables(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    # All three params Variable (default).
    tab.reset_for_new_run(n_planned_trials=2)
    tab.add_trial(_trial(0, x=5, y=10, value=1.0))
    # Hint page visible (index 1).
    assert tab._heatmap._stack.currentIndex() == 1


# ─── run-button step-validation gate ───────────────────────────────────────


def test_run_button_disabled_when_variable_step_is_zero(qapp: QApplication) -> None:
    """The optimizer-tab must gate Run on the RangeEditor's validity
    so the user doesn't even reach the ``Invalid range: step must be
    > 0`` error path. Tooltip names the offending param."""
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    assert tab._run_btn.isEnabled()
    threshold_row = tab._range_editor._rows["threshold"]
    threshold_row._float_step.setMinimum(0.0)
    threshold_row._float_step.setValue(0.0)
    assert not tab._run_btn.isEnabled()
    assert "threshold" in tab._run_btn.toolTip()


def test_run_button_re_enables_when_step_restored(qapp: QApplication) -> None:
    tab = _build_tab(qapp)
    tab._strategy_combo.setCurrentIndex(tab._strategy_combo.findText("SmaCrossover"))
    threshold_row = tab._range_editor._rows["threshold"]
    threshold_row._float_step.setMinimum(0.0)
    threshold_row._float_step.setValue(0.0)
    assert not tab._run_btn.isEnabled()
    threshold_row._float_step.setValue(0.05)
    assert tab._run_btn.isEnabled()
    assert tab._run_btn.toolTip() == ""
