"""GUI application bootstrap.

`bootstrap()` returns a fully-configured `QApplication`: bundled fonts
loaded, global stylesheet applied, pyqtgraph theme installed. Call it
once, at the top of `tickforge gui` (and at the top of any GUI test
that spins up a real app).

The function is **idempotent** with respect to `QApplication.instance()`
— if Qt already has an application object (typical in tests with a
session-scoped `qapp` fixture), we attach our theme to it instead of
constructing a second one (Qt forbids two QApplications per process).
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication

from tickforge.gui.fonts import load_bundled_fonts
from tickforge.gui.theme import apply_pyqtgraph_theme, build_stylesheet
from tickforge.logging import get_logger

__all__ = ["bootstrap"]

_log = get_logger(__name__)


def bootstrap(argv: list[str] | None = None) -> QApplication:
    """Return a themed `QApplication`. Constructs one if Qt doesn't have
    one yet; otherwise reuses the existing instance.

    Side effects:
      * **Application-wide `QLocale` forced to ``QLocale.c()``** so every
        QDoubleSpinBox / QSpinBox / QLocale-aware parser uses ``.`` as
        the decimal separator regardless of the OS region. Without this,
        a user on a German system would type ``0,00001`` into the
        optimizer's float-step spinbox and Qt would parse it as
        ``0.0`` (comma read as thousand-grouping) — which then fails
        the optimizer's ``FloatRange: step must be > 0`` validator.
        Forcing the C locale here is the single chokepoint; we must set
        it **before** the ``QApplication`` constructor runs, otherwise
        Qt latches the OS locale onto each widget at construction time
        and re-defaulting later doesn't propagate.
      * Bundled Inter / JetBrains Mono fonts are registered with
        `QFontDatabase` (warns via structlog if any are missing).
      * Global QSS from `build_stylesheet()` is applied.
      * pyqtgraph globals (`background`, `foreground`, `antialias`) are
        set from theme tokens.
    """
    # Force the C locale BEFORE any QApplication construction. This is
    # idempotent and cheap — calling it again on reuse is harmless and
    # actively useful if some piece of code mutated the default between
    # `bootstrap()` calls.
    QLocale.setDefault(QLocale.c())

    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        # Reuse — e.g. inside the session-scoped pytest fixture.
        app = existing
        _log.debug("gui.app.reuse_existing")
    else:
        app = QApplication(argv if argv is not None else sys.argv)
        app.setApplicationName("TickForge")
        app.setOrganizationName("TickForge")
        app.setOrganizationDomain("tickforge.local")
        _log.debug("gui.app.created")

    load_bundled_fonts()
    app.setStyleSheet(build_stylesheet())
    apply_pyqtgraph_theme()
    return app
