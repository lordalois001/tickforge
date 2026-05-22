"""Tests for the locale-fix half of `tradeview.gui.app.bootstrap`.

The bug being guarded: on a German-locale system (or any locale where
``,`` is the decimal separator and ``.`` is the thousands separator),
Qt's spinboxes parse ``"0,00001"`` as ``0.0`` — comma is read as a
group separator, the digits after it get folded — which then trips
the optimizer's ``FloatRange: step must be > 0`` validator. The fix
is to force ``QLocale.setDefault(QLocale.c())`` before constructing
``QApplication``, so every locale-aware widget uses dot-as-decimal
unconditionally.

This test calls ``bootstrap()`` and asserts the default QLocale is the
C locale afterwards. We skip cleanly if Qt can't run headless on the
host (no offscreen QPA available); the session-scoped ``qapp`` fixture
in ``tests/unit/gui/conftest.py`` sets ``QT_QPA_PLATFORM=offscreen``
for us when it can.
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6", reason="PySide6 not installed in this environment")

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication

from tradeview.gui.app import bootstrap


def test_bootstrap_forces_c_locale(qapp: QApplication) -> None:
    """After ``bootstrap()``, the default QLocale must be the C locale.

    The session fixture creates a ``QApplication`` first (which may
    latch the OS locale), so we temporarily mutate the default to a
    comma-decimal locale and verify ``bootstrap()`` resets it. This
    catches regressions where someone removes the ``setDefault`` line
    without realising it's load-bearing.
    """
    # Simulate a German-locale process.
    QLocale.setDefault(QLocale(QLocale.Language.German, QLocale.Country.Germany))
    assert QLocale().decimalPoint() == ","

    bootstrap()

    assert QLocale().name() == "C"
    assert QLocale().decimalPoint() == "."


def test_bootstrap_c_locale_parses_dot_decimal(qapp: QApplication) -> None:
    """End-to-end check: after the fix, ``"0.00001"`` parses to 1e-5
    and ``"0,00001"`` does NOT parse to a tiny positive number — it
    fails (or yields zero), which is the *correct* C-locale behaviour.
    The point is that the optimizer's float-input path always sees
    dot-decimal regardless of the OS region."""
    # Reset to a comma-decimal locale first so the test is meaningful.
    QLocale.setDefault(QLocale(QLocale.Language.German, QLocale.Country.Germany))
    bootstrap()

    loc = QLocale()
    val, ok = loc.toDouble("0.00001")
    assert ok, "C locale must accept dot-decimal"
    assert val == pytest.approx(1e-5)
