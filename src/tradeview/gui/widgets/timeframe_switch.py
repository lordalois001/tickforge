"""Timeframe-switch button group.

Three checkable buttons — M1 / M5 / M15 — wired as a mutually exclusive
`QButtonGroup`. Phase-4 only ships these three (per the roadmap line);
S1 is the matching atom and not a user-facing timeframe, M30+ comes
later.

Signal: `timeframeChanged(Timeframe)` emitted on every click.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QPushButton,
    QWidget,
)

from tradeview.data.types import Timeframe

__all__ = ["TimeframeSwitch"]


# Order matters — drives both the visual order and the default.
_TIMEFRAMES: tuple[Timeframe, ...] = (Timeframe.M1, Timeframe.M5, Timeframe.M15)


class TimeframeSwitch(QWidget):
    """Three-button selector for the chart timeframe.

    Default selection: M5 (matches the SMA-crossover validation
    strategy which is the Phase-4 demo). Callers can override via
    `set_timeframe()`.
    """

    timeframeChanged = Signal(Timeframe)  # noqa: N815 — Qt signal convention

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._buttons: dict[Timeframe, QPushButton] = {}
        for tf in _TIMEFRAMES:
            btn = QPushButton(tf.value.upper(), self)
            btn.setCheckable(True)
            btn.setProperty("timeframeButton", True)
            self._buttons[tf] = btn
            self._group.addButton(btn)
            layout.addWidget(btn)
        # Wire AFTER all buttons are in the group so the initial
        # set_timeframe doesn't fire spuriously twice.
        self._group.buttonClicked.connect(self._on_click)
        self.set_timeframe(Timeframe.M5)
        self.setLayout(layout)

    # ─── public API ──────────────────────────────────────────────────

    def set_timeframe(self, tf: Timeframe) -> None:
        """Programmatically select `tf`. Silent — does not emit
        `timeframeChanged`."""
        btn = self._buttons.get(tf)
        if btn is None:
            raise ValueError(
                f"TimeframeSwitch: timeframe {tf!r} is not one of "
                f"{[t.value for t in _TIMEFRAMES]!r}"
            )
        # blockSignals on the group so the click handler doesn't fire.
        blocked = self._group.blockSignals(True)
        try:
            btn.setChecked(True)
        finally:
            self._group.blockSignals(blocked)

    def current_timeframe(self) -> Timeframe:
        for tf, btn in self._buttons.items():
            if btn.isChecked():
                return tf
        # The group is exclusive and we always start with M5 checked;
        # this branch is for defensive completeness only.
        return Timeframe.M5  # pragma: no cover

    # ─── internals ───────────────────────────────────────────────────

    def _on_click(self, _btn: QPushButton) -> None:
        self.timeframeChanged.emit(self.current_timeframe())
