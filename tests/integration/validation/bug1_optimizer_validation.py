"""V-Bug1: Optimizer-Validation visual verification.

Reproduces the GUI bug from manual verification:
1. Default state with 12 Variable params + Grid method → 17 quadrillion
   trials in the pre-run warning, but the Run button stayed enabled.

This script renders the post-fix states so we can confirm the
validation gate actually shows up on screen:

* ``bug1_insane_range_disabled_state.png`` — AsiaFakeout, three rows
  set Variable on Grid method → Run button disabled with a "Grid
  would produce N trials" tooltip.
* ``bug1_valid_range_enabled_state.png`` — AsiaFakeout, one row set
  Variable on Bayesian method (default n_trials=300) → Run button
  enabled, no tooltip.

Run:

    uv run python -m tests.integration.validation.bug1_optimizer_validation
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QSize, QTimer
from PySide6.QtWidgets import QApplication

from tradeview.discovery.registry import Registry
from tradeview.gui.app import bootstrap
from tradeview.gui.main_window import MainWindow
from tradeview.gui.widgets.optimizer_tab import OptimizerMethod

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "phase-5c-part2-screenshots" / "v2"


def _spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _grab_widget(widget: Any, path: Path) -> None:
    """Grab a single widget (not the whole window) — clearer screenshot
    for tab-scoped bugs without bottom-splitter cropping."""
    for _ in range(5):
        QApplication.processEvents()
    widget.repaint()
    QApplication.processEvents()
    pix = widget.grab()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pix.save(str(path), "PNG")
    rel = path.relative_to(OUT_DIR.parents[2])
    print(f"  saved {rel} ({pix.width()}x{pix.height()})", flush=True)


def _focus_optimizer(win: MainWindow) -> None:
    for i in range(win.bottom_tabs.count()):
        if win.bottom_tabs.tabText(i) == "Optimizer":
            win.bottom_tabs.setCurrentIndex(i)
            break


def main() -> int:
    bootstrap()
    print(f"Bug-1 Optimizer-Validation screenshots -> {OUT_DIR}")

    win = MainWindow()
    win.resize(QSize(1600, 1000))
    win.show()
    _spin(80)

    # Discover strategies from the project's strategies/ folder; this
    # is what the GUI does on startup once a folder is selected.
    strategies_dir = Path(__file__).resolve().parents[3] / "strategies"
    result = Registry().scan(strategies_dir=strategies_dir)
    win.strategy_tester_tab.set_strategies(dict(result.strategies))
    win.optimizer_tab.set_strategies(dict(result.strategies))
    print(f"  discovered strategies: {sorted(result.strategies)}")

    tab = win.optimizer_tab
    tab._strategy_combo.setCurrentText("AsiaFakeout")  # type: ignore[attr-defined]
    _focus_optimizer(win)
    _spin(150)
    print(f"  rows present: {sorted(tab._range_editor._rows)[:5]}…")  # type: ignore[attr-defined]

    print("\n[1] Grid + multiple Variable → Run disabled (cap tooltip)")
    # Force Grid method (default is Bayesian post-fix); flip three rows
    # to Variable so the Cartesian product exceeds the 10k cap.
    tab._method_combo.setCurrentIndex(  # type: ignore[attr-defined]
        tab._method_combo.findData(OptimizerMethod.GRID)  # type: ignore[attr-defined]
    )
    for name in ("asia_session_start", "min_asia_box_pips", "atr_period"):
        if name in tab._range_editor._rows:  # type: ignore[attr-defined]
            tab._range_editor._rows[name]._variable_cb.setChecked(True)  # type: ignore[attr-defined]
    _spin(80)
    btn = tab._run_btn  # type: ignore[attr-defined]
    print(f"    Run enabled? {btn.isEnabled()} (expect False)")
    print(f"    Tooltip:     {btn.toolTip()!r}")
    # Resize the tab to a reasonable export size before grabbing so the
    # Parameter-Ranges section + Run button are both visible.
    tab.resize(1500, 900)
    _grab_widget(tab, OUT_DIR / "bug1_insane_range_disabled_state.png")

    print("\n[2] Bayesian + one Variable → Run enabled")
    # Switch to Bayesian (no Grid cap) and clear the extra Variables —
    # keep just one so we have a valid search space.
    tab._method_combo.setCurrentIndex(  # type: ignore[attr-defined]
        tab._method_combo.findData(OptimizerMethod.BAYESIAN)  # type: ignore[attr-defined]
    )
    for name in ("min_asia_box_pips", "atr_period"):
        if name in tab._range_editor._rows:  # type: ignore[attr-defined]
            tab._range_editor._rows[name]._variable_cb.setChecked(False)  # type: ignore[attr-defined]
    _spin(80)
    print(f"    Run enabled? {btn.isEnabled()} (expect True)")
    print(f"    Tooltip:     {btn.toolTip()!r}")
    tab.resize(1500, 900)
    _grab_widget(tab, OUT_DIR / "bug1_valid_range_enabled_state.png")

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
