"""Smoke tests for `tradeview.gui.app.bootstrap`.

We don't assert on the rendered look (that's what the validation
screenshots in the PR are for). We just verify:

* The function returns a `QApplication` whose stylesheet is non-empty
  after the call (proves `build_stylesheet()` was applied).
* Calling it twice doesn't create a second `QApplication` — the
  one-per-process Qt invariant is honored.
* pyqtgraph picks up the theme: after bootstrap, `pg.getConfigOption(
  "background")` matches the theme `bg_primary`.
"""

from __future__ import annotations

import pyqtgraph as pg
from PySide6.QtWidgets import QApplication

from tradeview.gui.app import bootstrap
from tradeview.gui.theme import colors


def test_bootstrap_returns_themed_qapplication(qapp: QApplication) -> None:
    app = bootstrap()
    assert app is qapp  # session fixture instance is reused
    assert app.styleSheet(), "stylesheet must be non-empty after bootstrap"


def test_bootstrap_is_idempotent(qapp: QApplication) -> None:
    a = bootstrap()
    b = bootstrap()
    assert a is b


def test_bootstrap_configures_pyqtgraph(qapp: QApplication) -> None:
    bootstrap()
    assert pg.getConfigOption("background") == colors.bg_primary
    assert pg.getConfigOption("foreground") == colors.text_primary
