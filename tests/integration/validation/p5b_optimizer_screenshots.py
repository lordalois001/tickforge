"""V-P5b: Phase-5b Optimizer-GUI screenshots.

Self-contained headless (offscreen) Qt run that does NOT touch
TimescaleDB. We populate the OptimizerTab via its public setters
and feed synthetic Trial objects through ``add_trial`` to produce
three representative states:

* ``01_optimizer_config.png`` -- empty tab, strategy selected,
  RangeEditor showing rows for a 3-parameter strategy.
* ``02_optimizer_running.png`` -- progress bar at ~60 %, partial
  trials table, "(N in flight)"-state visible in the status label.
* ``03_optimizer_done_heatmap.png`` -- fully populated trials table
  plus the 2D heatmap rendered for two Variable params.

Run::

    uv run python -m tests.integration.validation.p5b_optimizer_screenshots
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QSize, QTimer
from PySide6.QtWidgets import QApplication

from tickforge.data.types import Bar, Timeframe
from tickforge.gui.app import bootstrap
from tickforge.gui.main_window import MainWindow
from tickforge.gui.widgets.optimizer_tab import (
    OptimizerMethod,
    OptimizerTabState,
)
from tickforge.optimization.params import FloatParam, IntParam
from tickforge.optimization.trial import Trial
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "phase-5b-screenshots"


class _SmaCrossover(Strategy):
    """Synthetic strategy for the screenshots. Realistic-looking
    parameter set without any actual indicator logic."""

    version = "0.1.0"
    timeframes = (Timeframe.M5,)
    fast = IntParam(default=10, low=2, high=50, step=1)
    slow = IntParam(default=30, low=5, high=200, step=1)
    threshold = FloatParam(default=0.5, low=0.0, high=1.0, step=0.05)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _spin(ms: int) -> None:
    """Pump the Qt event loop for ``ms`` milliseconds."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _grab(win: MainWindow, path: Path) -> None:
    for _ in range(5):
        QApplication.processEvents()
    win.repaint()
    QApplication.processEvents()
    pix = win.grab()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pix.save(str(path), "PNG")
    print(f"  saved {path.relative_to(OUT_DIR.parent.parent)}", flush=True)


def _trial(num: int, *, fast: int, slow: int, value: float) -> Trial:
    """Synthetic completed trial for the table + heatmap."""
    return Trial(
        trial_number=num,
        params={"fast": fast, "slow": slow},
        cache_key=f"key-{num}",
        status="completed",
        metrics={"duration_ms": 42.0},
        objective_value=value,
    )


def main() -> int:
    bootstrap()
    print(f"Phase-5b Optimizer-GUI screenshots -> {OUT_DIR}")

    win = MainWindow()
    win.resize(QSize(1600, 1000))
    win.show()
    _spin(50)

    tab = win.optimizer_tab
    tab.set_strategies({"SmaCrossover": _SmaCrossover})
    tab.set_symbols(["NQ_100", "ES", "EUR_USD"])
    # Pin the third parameter so the heatmap can render 2D later.
    tab._strategy_combo.setCurrentText("SmaCrossover")  # type: ignore[attr-defined]
    tab._range_editor._rows["threshold"]._variable_cb.setChecked(False)  # type: ignore[attr-defined]
    # Pick a non-default method to demonstrate the combo populated.
    tab._method_combo.setCurrentIndex(  # type: ignore[attr-defined]
        tab._method_combo.findData(OptimizerMethod.GRID)  # type: ignore[attr-defined]
    )
    # Focus the optimizer tab so it's visible in the screenshot.
    for i in range(win.bottom_tabs.count()):
        if win.bottom_tabs.tabText(i) == "Optimizer":
            win.bottom_tabs.setCurrentIndex(i)
            break
    _spin(120)

    print("\n[1] Empty config state")
    _grab(win, OUT_DIR / "01_optimizer_config.png")

    print("\n[2] Running state (~60 %)")
    n_planned = 30
    tab.reset_for_new_run(n_planned_trials=n_planned)
    tab.set_state(OptimizerTabState.RUNNING, "Running optimization...")
    tab.increment_in_flight(n_planned)
    # Pump ~18 trials so the progress bar sits well past half.
    for i in range(18):
        fast = 5 + (i % 5) * 5
        slow = 30 + (i // 5) * 10
        value = 1.0 + ((i * 17) % 13) / 13.0
        tab.add_trial(_trial(i, fast=fast, slow=slow, value=value))
    _spin(80)
    _grab(win, OUT_DIR / "02_optimizer_running.png")

    print("\n[3] Done state with heatmap")
    # Finish the rest with values that form a clear gradient over the
    # 2D space so the heatmap is visually informative.
    for i in range(18, n_planned):
        fast = 5 + (i % 5) * 5
        slow = 30 + (i // 5) * 10
        # Gradient: higher fast + lower slow -> higher objective.
        value = (fast / 50.0) * (1.5 - slow / 200.0) + 0.5
        tab.add_trial(_trial(i, fast=fast, slow=slow, value=value))
    tab.set_state(OptimizerTabState.DONE, "Done. Best objective: 1.92")
    _spin(120)
    _grab(win, OUT_DIR / "03_optimizer_done_heatmap.png")

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
