"""Order-book stub for the right-side of the chart in replay view.

Phase 5 ships a placeholder: the simulated broker discards each order
the instant it fills, and we don't currently keep a "snapshot of
pending orders at time T" history during the run. Wiring that up means
either replaying the order events from the EventLog or recording a
per-bar pending-orders snapshot in the engine — both are Phase-7
concerns when live order routing arrives anyway.

For now we render a small placeholder that the strategy-tester layout
can drop into its sidebar. The widget keeps the public surface a real
implementation would need (``set_orders(orders)``, ``clear()``) so the
later swap is a re-implementation, not an API change.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from tickforge.gui.theme import colors

__all__ = ["OrderBookStub"]


class OrderBookStub(QWidget):
    """Phase-5 stand-in for the eventual open-orders table."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        title = QLabel("Open Orders", self)
        title.setStyleSheet(f"color: {colors.text_secondary}; font-weight: 600;")
        layout.addWidget(title)
        self._placeholder = QLabel("No order-book history captured in Phase 5.", self)
        self._placeholder.setWordWrap(True)
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._placeholder.setStyleSheet(f"color: {colors.text_disabled};")
        layout.addWidget(self._placeholder, 1)

    # API the real implementation will need; harmless no-ops today.
    def set_orders(self, orders: object) -> None:
        pass

    def clear(self) -> None:
        pass
