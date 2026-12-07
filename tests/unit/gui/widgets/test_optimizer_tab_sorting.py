"""The trials table must sort by value, not by the formatted text."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from tickforge.gui.widgets.optimizer_tab import OptimizerTab
from tickforge.optimization.trial import Trial


def test_auto_sort_ranks_objectives_numerically(qapp: QApplication) -> None:
    tab = OptimizerTab()
    tab.reset_for_new_run(n_planned_trials=5)
    for number, value in enumerate([-10.0, 9.0, None, -2.0, 100.0]):
        tab.add_trial(
            Trial(
                trial_number=number,
                params={},
                cache_key=str(number),
                optimizer_run_id=1,
                objective_value=value,
                status="completed",
            )
        )

    model = tab._table_model
    shown = [model.item(row, 2).text() for row in range(model.rowCount())]

    # Trials without an objective go to the bottom.
    assert shown == ["100.0000", "9.0000", "-2.0000", "-10.0000", "—"]
