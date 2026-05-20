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

import qtawesome as qta
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QComboBox, QCompleter, QLineEdit, QWidget

from tradeview.gui.theme import colors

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
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        # Substring matching so typing "NQ" finds NQ_100 even when the
        # combo isn't open.
        self.setCompleter(QCompleter(self))
        completer = self.completer()
        if completer is not None:
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        # Search icon inside the line-edit (TradingView-style).
        line_edit = self.lineEdit()
        if line_edit is not None:
            line_edit.setPlaceholderText("Search symbol…")
            line_edit.setClearButtonEnabled(True)
            search_action = QAction(self)
            search_action.setIcon(qta.icon("mdi.magnify", color=colors.text_secondary))
            line_edit.addAction(search_action, QLineEdit.ActionPosition.LeadingPosition)
        # Style hook so the global stylesheet can paint this combo as
        # a search field (different padding / border treatment).
        self.setProperty("searchField", True)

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
            # Re-seed the completer model so type-ahead picks up the
            # new symbol list.
            completer = self.completer()
            if completer is not None:
                completer.setModel(self.model())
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
        # Hide the placeholder from the line-edit so the user just sees
        # "Search symbol…" with the icon — looks cleaner than a greyed
        # "No symbols available" inside the field.
        line_edit = self.lineEdit()
        if line_edit is not None:
            line_edit.clear()

    def _on_current_changed(self, text: str) -> None:
        # `text` may transiently be a partial completer match. Only
        # emit when the value is one of the registered symbols.
        if self._populated and text != EMPTY_PLACEHOLDER and text in self._known_symbols():
            self.symbolChanged.emit(text)

    def _known_symbols(self) -> set[str]:
        return {self.itemText(i) for i in range(self.count())}
