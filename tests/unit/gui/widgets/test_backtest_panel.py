"""The backtest panel follows the stored data and the top bar."""

from __future__ import annotations

from datetime import UTC, datetime

from PySide6.QtWidgets import QApplication

from tickforge.data.types import Timeframe
from tickforge.gui.widgets.strategy_tester_tab import StrategyTesterTab


def _dates(tab: StrategyTesterTab) -> tuple[str, str]:
    return tab._start_edit.text(), tab._end_edit.text()


def test_period_defaults_to_the_last_stored_month(qapp: QApplication) -> None:
    tab = StrategyTesterTab()

    tab.set_data_range(
        datetime(2024, 1, 1, 23, 0, tzinfo=UTC), datetime(2026, 5, 18, 20, 14, tzinfo=UTC)
    )

    # The end is exclusive, so the last stored day is included.
    assert _dates(tab) == ("2026-04-19", "2026-05-19")


def test_preset_never_starts_before_the_data(qapp: QApplication) -> None:
    tab = StrategyTesterTab()
    tab.set_data_range(datetime(2026, 5, 10, tzinfo=UTC), datetime(2026, 5, 18, tzinfo=UTC))

    tab._preset_buttons["1Y"].click()

    assert _dates(tab)[0] == "2026-05-10"


def test_symbol_and_timeframe_come_from_outside(qapp: QApplication) -> None:
    tab = StrategyTesterTab()
    tab.set_symbols(["ES", "NQ_100"])

    tab.set_symbol("NQ_100")
    tab.set_timeframe(Timeframe.M15)

    assert (tab._symbol_combo.currentText(), tab._tf_combo.currentText()) == ("NQ_100", "15m")
