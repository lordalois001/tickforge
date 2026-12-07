"""StrategyTesterTab — backtest configuration UI."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtCore import QDateTime

from tickforge.data.types import Timeframe
from tickforge.gui.widgets.strategy_tester_tab import (
    RunRequest,
    RunState,
    StrategyTesterTab,
)
from tickforge.optimization.params import IntParam
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext


class _MyStrategy(Strategy):
    version = "0.1.0"

    period = IntParam(default=14, low=5, high=50)

    def on_bar(self, ctx: StrategyContext, bar: object) -> None:
        pass


def _populated_tab() -> StrategyTesterTab:
    tab = StrategyTesterTab()
    tab.set_symbols(["NQ_100", "ES"])
    tab.set_strategies({"MyStrategy": _MyStrategy})
    return tab


def test_tab_initial_state(qapp: object) -> None:
    tab = StrategyTesterTab()
    assert tab.run_state is RunState.IDLE


def test_set_symbols_populates_combo(qapp: object) -> None:
    tab = StrategyTesterTab()
    tab.set_symbols(["NQ_100", "ES"])
    assert tab._symbol_combo.count() == 2  # type: ignore[attr-defined]


def test_set_strategies_populates_combo_and_editor(qapp: object) -> None:
    tab = _populated_tab()
    assert tab._strategy_combo.count() == 1  # type: ignore[attr-defined]
    # Selecting a strategy attaches a ParameterEditor.
    assert tab._params_editor is not None  # type: ignore[attr-defined]


def test_run_clicked_emits_run_request(qapp: object) -> None:
    tab = _populated_tab()
    payload: list[RunRequest] = []
    tab.runRequested.connect(payload.append)  # type: ignore[attr-defined]
    tab._on_run_clicked()  # type: ignore[attr-defined]
    assert len(payload) == 1
    req = payload[0]
    assert req.symbol == "NQ_100"
    assert req.timeframe is Timeframe.M5
    assert req.strategy_cls is _MyStrategy
    assert "period" in req.params


def test_run_clicked_without_symbol_marks_failed(qapp: object) -> None:
    tab = StrategyTesterTab()
    tab.set_strategies({"MyStrategy": _MyStrategy})
    tab._on_run_clicked()  # type: ignore[attr-defined]
    assert tab.run_state is RunState.FAILED


def test_run_clicked_with_end_before_start_marks_failed(qapp: object) -> None:
    tab = _populated_tab()
    now = datetime.now(UTC).replace(microsecond=0)
    tab._end_edit.setDateTime(QDateTime(now - timedelta(days=10)))  # type: ignore[attr-defined]
    tab._start_edit.setDateTime(QDateTime(now))  # type: ignore[attr-defined]
    tab._on_run_clicked()  # type: ignore[attr-defined]
    assert tab.run_state is RunState.FAILED


def test_set_run_state_transitions(qapp: object) -> None:
    tab = _populated_tab()
    tab.set_run_state(RunState.RUNNING)
    assert tab._run_btn.isEnabled() is False  # type: ignore[attr-defined]
    # `isHidden()` reflects the explicit visibility flag without
    # cascading from the (unshown) parent in this test environment.
    assert tab._progress.isHidden() is False  # type: ignore[attr-defined]

    tab.set_run_state(RunState.DONE, "12 trades, +$3,400")
    assert tab._run_btn.isEnabled() is True  # type: ignore[attr-defined]
    assert "12 trades" in tab._status_label.text()  # type: ignore[attr-defined]

    tab.set_run_state(RunState.FAILED, "DB down")
    assert tab._run_btn.isEnabled() is True  # type: ignore[attr-defined]


def test_set_progress_clamps(qapp: object) -> None:
    tab = StrategyTesterTab()
    tab.set_progress(-10)
    assert tab._progress.value() == 0  # type: ignore[attr-defined]
    tab.set_progress(150)
    assert tab._progress.value() == 100  # type: ignore[attr-defined]


def test_set_progress_detail_formats_bars_and_eta(qapp: object) -> None:
    """`set_progress_detail` renders "Bar X/Y (Z%) — ETA Z min" in the
    status label so the user can see live progress + ETA during a
    backtest. Negative ETA → "ETA --" (not enough samples yet)."""
    tab = StrategyTesterTab()
    tab.set_progress_detail(1_500, 10_000, eta_seconds=42.0)
    text = tab._status_label.text()  # type: ignore[attr-defined]
    assert "1,500" in text
    assert "10,000" in text
    assert "15%" in text
    assert "ETA 42s" in text

    # > 60s → minute formatting.
    tab.set_progress_detail(1_500, 10_000, eta_seconds=125.0)
    assert "ETA 2m" in tab._status_label.text()  # type: ignore[attr-defined]

    # Pre-sample sentinel → "ETA --".
    tab.set_progress_detail(0, 10_000, eta_seconds=-1.0)
    assert "ETA --" in tab._status_label.text()  # type: ignore[attr-defined]

    # Defensive: zero total → no-op (no crash, no text change).
    tab._status_label.setText("untouched")  # type: ignore[attr-defined]
    tab.set_progress_detail(0, 0, eta_seconds=0.0)
    assert tab._status_label.text() == "untouched"  # type: ignore[attr-defined]


if __name__ == "__main__":
    pytest.main([__file__])
