"""Modal shown when the user opens a *cached* trial in the replay.

Backed by the Phase-5b plan adjustment #1. A trial with
``status='cached'`` carries a ``backtest_run_id`` that points at a
PRIOR run's EventLog -- the cached trial itself never executed.
Clicking "Show in Replay" on such a trial without warning would open
the prior run's replay silently, which is confusing: the user thinks
they're seeing this trial's behaviour and they're actually seeing the
identical earlier one.

The dialog states the situation in one sentence and offers two
explicit choices:

* **Open original replay** -- accept that the playback is from the
  earlier `backtest_run_id` and proceed.
* **Re-run trial** -- discard the cache, force a fresh backtest with
  these params, then open *that* replay.

A third path (Cancel) is implicit via Esc / close-button -- the
caller is expected to treat that as a no-op.
"""

from __future__ import annotations

from enum import IntEnum

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tickforge.gui.theme import colors, fonts

__all__ = ["CacheHitChoice", "CacheHitReplayDialog"]


class CacheHitChoice(IntEnum):
    """Return code from :class:`CacheHitReplayDialog`.

    Maps cleanly to QDialog's accepted/rejected semantics: the two
    affirmative options are positive ints, "cancelled" is 0 so a
    ``QDialog.exec()`` boolean read still works as expected.
    """

    CANCELLED = 0
    OPEN_ORIGINAL = 1
    RE_RUN_TRIAL = 2


class CacheHitReplayDialog(QDialog):
    """Two-button confirmation dialog for cached-trial replay clicks."""

    def __init__(
        self,
        backtest_run_id: int,
        trial_number: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cached trial — choose how to replay")
        self.setModal(True)
        self._choice: CacheHitChoice = CacheHitChoice.CANCELLED

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(14)

        message = QLabel(
            f"Trial #{trial_number} reused an earlier backtest "
            f"(backtest_run_id #{backtest_run_id}). "
            f"Its event log belongs to that earlier run, not to this trial.\n\n"
            f"Open the original replay, or re-run this trial to generate a "
            f"fresh event log?",
            self,
        )
        message.setWordWrap(True)
        message.setStyleSheet(
            f"color: {colors.text_primary}; "
            f"font-family: '{fonts.body.family}'; "
            f"font-size: {fonts.body.size_px}px;"
        )
        layout.addWidget(message)

        # Use a QDialogButtonBox so the buttons honour OS-native
        # ordering on macOS / Linux without us hard-coding positions.
        buttons = QDialogButtonBox(self)
        self._open_btn: QPushButton = buttons.addButton(
            "Open original replay", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self._rerun_btn: QPushButton = buttons.addButton(
            "Re-run trial", QDialogButtonBox.ButtonRole.ActionRole
        )
        cancel_btn = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self._open_btn.clicked.connect(self._on_open)
        self._rerun_btn.clicked.connect(self._on_rerun)
        cancel_btn.clicked.connect(self._on_cancel)
        layout.addWidget(buttons)

        # Default button is the conservative one (open the existing
        # replay) -- pressing Enter does the cheap thing, not the
        # expensive one.
        self._open_btn.setDefault(True)
        self._open_btn.setFocus(Qt.FocusReason.OtherFocusReason)

    # ─── public ─────────────────────────────────────────────────────

    def choice(self) -> CacheHitChoice:
        """Return the user's selection after ``exec()`` completes."""
        return self._choice

    # ─── handlers ──────────────────────────────────────────────────

    def _on_open(self) -> None:
        self._choice = CacheHitChoice.OPEN_ORIGINAL
        self.accept()

    def _on_rerun(self) -> None:
        self._choice = CacheHitChoice.RE_RUN_TRIAL
        self.accept()

    def _on_cancel(self) -> None:
        self._choice = CacheHitChoice.CANCELLED
        self.reject()
