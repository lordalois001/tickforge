"""GUI application bootstrap.

`bootstrap()` returns a fully-configured `QApplication`: bundled fonts
loaded, global stylesheet applied, pyqtgraph theme installed. Call it
once, at the top of `tradeview gui` (and at the top of any GUI test
that spins up a real app).

The function is **idempotent** with respect to `QApplication.instance()`
— if Qt already has an application object (typical in tests with a
session-scoped `qapp` fixture), we attach our theme to it instead of
constructing a second one (Qt forbids two QApplications per process).
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from tradeview.gui.fonts import load_bundled_fonts
from tradeview.gui.theme import apply_pyqtgraph_theme, build_stylesheet
from tradeview.logging import get_logger

__all__ = ["bootstrap"]

_log = get_logger(__name__)


def bootstrap(argv: list[str] | None = None) -> QApplication:
    """Return a themed `QApplication`. Constructs one if Qt doesn't have
    one yet; otherwise reuses the existing instance.

    Side effects:
      * Bundled Inter / JetBrains Mono fonts are registered with
        `QFontDatabase` (warns via structlog if any are missing).
      * Global QSS from `build_stylesheet()` is applied.
      * pyqtgraph globals (`background`, `foreground`, `antialias`) are
        set from theme tokens.
    """
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        # Reuse — e.g. inside the session-scoped pytest fixture.
        app = existing
        _log.debug("gui.app.reuse_existing")
    else:
        app = QApplication(argv if argv is not None else sys.argv)
        app.setApplicationName("TradeView")
        app.setOrganizationName("TradeView")
        app.setOrganizationDomain("tradeview.local")
        _log.debug("gui.app.created")

    load_bundled_fonts()
    app.setStyleSheet(build_stylesheet())
    apply_pyqtgraph_theme()
    return app
