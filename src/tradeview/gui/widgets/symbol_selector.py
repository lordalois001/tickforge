"""Symbol-selector dropdown.

A `QComboBox` populated by `BarRepository.list_symbols()`. The empty
state is explicit: if the DB has no symbols registered, the combo
shows a disabled "No symbols available" placeholder and a tooltip
with the exact `tradeview symbols add ...` invocation the user needs.
This is the visible side of CLAUDE.md's "leere DB ist nicht silent
empty" rule.

The widget exposes `set_symbols(list[str])` for callers that already
have the data (the typical async flow does the DB call from the
main-window code, then hands the list to the widget). It also exposes
`current_symbol() -> str | None` which is `None` exactly when the
list is empty.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QWidget

__all__ = ["SymbolSelector"]


EMPTY_PLACEHOLDER = "No symbols available"
EMPTY_TOOLTIP = (
    "No canonical symbols registered yet.\n"
    "Run e.g.:\n"
    "  tradeview symbols add NQ_100 \\\n"
    "      --asset-class future --tick-size 0.25 --tick-value 5"
)


class SymbolSelector(QComboBox):
    """Dropdown of canonical symbols.

    Signal:
      * `symbolChanged(str)` — emitted when the user (or a programmatic
        `setCurrentText`) selects a different symbol. Not emitted in the
        empty-state.
    """

    symbolChanged = Signal(str)  # noqa: N815 — Qt signal convention

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._populated = False
        self._show_empty_state()
        self.currentTextChanged.connect(self._on_current_changed)

    # ─── public API ──────────────────────────────────────────────────

    def set_symbols(self, symbols: list[str]) -> None:
        """Replace the dropdown contents with `symbols`. Selecting the
        first entry triggers `symbolChanged` exactly once."""
        # Block the signal while we rebuild — we'll fire exactly once
        # at the end if a selection actually exists.
        blocker = self.blockSignals(True)
        try:
            self.clear()
            if not symbols:
                self._populated = False
                self._show_empty_state()
                return
            self._populated = True
            self.setEnabled(True)
            self.setToolTip("")
            self.addItems(symbols)
            self.setCurrentIndex(0)
        finally:
            self.blockSignals(blocker)
        if self._populated:
            self.symbolChanged.emit(self.currentText())

    def current_symbol(self) -> str | None:
        """`None` in the empty-state, current text otherwise."""
        if not self._populated:
            return None
        return self.currentText()

    # ─── internals ───────────────────────────────────────────────────

    def _show_empty_state(self) -> None:
        self.addItem(EMPTY_PLACEHOLDER)
        self.setCurrentIndex(0)
        self.setEnabled(False)
        self.setToolTip(EMPTY_TOOLTIP)

    def _on_current_changed(self, text: str) -> None:
        if self._populated and text != EMPTY_PLACEHOLDER:
            self.symbolChanged.emit(text)
