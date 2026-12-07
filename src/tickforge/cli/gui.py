"""`tickforge gui` runner.

Imported lazily from `tickforge.cli.__init__` so the click group can
be assembled without pulling in PySide6 / pyqtgraph.

`run_gui(strategies_dir=...)` is the public entry point. It builds a
themed `QApplication`, installs qasync's QEventLoop as the asyncio
loop, constructs `MainWindow`, schedules its first async populate on
the next tick, and runs the event loop until window close.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import qasync

from tickforge.gui.app import bootstrap
from tickforge.gui.main_window import MainWindow
from tickforge.logging import get_logger

__all__ = ["run_gui"]

_log = get_logger(__name__)


def _default_strategies_dir() -> Path | None:
    """Walk up from this file to the repo root and append `strategies`.
    Returns `None` when nothing plausible exists (e.g. wheel install)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists():
            candidate = parent / "strategies"
            return candidate if candidate.exists() else None
    return None


def run_gui(*, strategies_dir: Path | None = None) -> None:
    sdir = strategies_dir if strategies_dir is not None else _default_strategies_dir()
    app = bootstrap()
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    window = MainWindow(strategies_dir=sdir)
    window.show()
    # Defer the first async populate to the next tick so the qasync
    # loop is running before `_populate_symbols` schedules itself.
    loop.call_later(0.01, window.start)

    _log.info("gui.starting", strategies_dir=str(sdir) if sdir else None)
    with loop:
        try:
            loop.run_forever()
        except KeyboardInterrupt:
            _log.info("gui.interrupted")
            sys.exit(130)
