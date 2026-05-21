"""Session-scoped QApplication fixture for GUI unit tests.

Many widgets fail to instantiate without a live QApplication. We create
one in offscreen mode (no real display required) so the same tests run
under CI and on the developer's machine.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])
    yield app
    # Do not call app.quit() — the QApplication is shared across the
    # whole pytest session and tearing it down per-test breaks Qt's
    # font-database state.
