"""Strategy-picker dropdown.

Fed from a `DiscoveryResult` produced by `tickforge.discovery.registry.
Registry`. The dropdown shows every concrete `Strategy` subclass found
in the `strategies/` directory, with the class' `description` as the
tooltip.

Empty state: when discovery returned no strategies, the dropdown shows
a disabled "No strategies found" placeholder and the tooltip points at
the `strategies/` directory the registry scanned. Same UX pattern as
`SymbolSelector`.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QWidget

from tickforge.discovery.registry import DiscoveryResult

__all__ = ["StrategyPicker"]


EMPTY_PLACEHOLDER_TEMPLATE = "No strategies in {dir} — Add one and click Refresh"
EMPTY_TOOLTIP_TEMPLATE = (
    "No strategies discovered in `{dir}/`.\n"
    "Add a Python file with a `Strategy` subclass (see\n"
    "`strategies/_template.py` for the shape) and click Refresh."
)
# Kept as a backwards-compatible alias for the existing test imports.
EMPTY_PLACEHOLDER = "No strategies found"


class StrategyPicker(QComboBox):
    """Dropdown of discovered `Strategy` subclasses.

    Signal:
      * `strategyChanged(str)` — emits the *strategy name* (per the
        `Strategy.name` class attribute, fallback class `__name__`) on
        every selection change.
    """

    strategyChanged = Signal(str)  # noqa: N815 — Qt signal convention

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._populated = False
        self._empty_text = ""  # set by _show_empty_state
        self._show_empty_state("strategies")
        self.currentTextChanged.connect(self._on_current_changed)

    # ─── public API ──────────────────────────────────────────────────

    def set_discovery_result(self, result: DiscoveryResult, source_dir: str) -> None:
        """Replace contents from a `DiscoveryResult`. `source_dir` is
        only used to make the empty-state tooltip self-explanatory."""
        blocker = self.blockSignals(True)
        try:
            self.clear()
            if not result.strategies:
                self._populated = False
                self._show_empty_state(source_dir)
                return
            self._populated = True
            self.setEnabled(True)
            for key, cls in sorted(result.strategies.items()):
                # Display label: prefer the human-readable `name` class
                # attribute over the raw class name. Falls back to the
                # registry key (typically the class name) so the dropdown
                # is never empty.
                display = getattr(cls, "name", None) or key
                self.addItem(display)
                tooltip_parts = [display]
                if hasattr(cls, "description") and cls.description:
                    tooltip_parts.append(cls.description)
                if hasattr(cls, "version") and cls.version:
                    tooltip_parts.append(f"v{cls.version}")
                self.setItemData(
                    self.count() - 1,
                    "\n".join(tooltip_parts),
                    role=3,  # Qt.ToolTipRole
                )
            self.setToolTip("")
            self.setCurrentIndex(0)
        finally:
            self.blockSignals(blocker)
        if self._populated:
            self.strategyChanged.emit(self.currentText())

    def current_strategy_name(self) -> str | None:
        if not self._populated:
            return None
        return self.currentText()

    # ─── internals ───────────────────────────────────────────────────

    def _show_empty_state(self, source_dir: str) -> None:
        # Pretty-print the dir for the placeholder; collapse $HOME → ~.
        path = Path(source_dir).expanduser()
        display_dir = str(path)
        with contextlib.suppress(ValueError):
            display_dir = "~/" + str(path.relative_to(Path.home()))
        self._empty_text = EMPTY_PLACEHOLDER_TEMPLATE.format(dir=display_dir)
        self.addItem(self._empty_text)
        self.setCurrentIndex(0)
        self.setEnabled(False)
        self.setToolTip(EMPTY_TOOLTIP_TEMPLATE.format(dir=display_dir))

    def _on_current_changed(self, text: str) -> None:
        if self._populated and text not in (self._empty_text, EMPTY_PLACEHOLDER):
            self.strategyChanged.emit(text)
