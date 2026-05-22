"""Bottom tab strip under the chart-and-volume area.

A `QTabWidget` with five tabs — Strategy Tester, Regime Detector,
Trading, Logs, Output — each currently showing a centered "Coming in
Phase X" label. The tabs themselves and the active-tab accent
underline live in the global stylesheet (`QTabBar::tab:selected`).

This Phase-4-UI commit ships *only* the structure; real tab contents
arrive in their respective phases. Decoupling the bar from real
content now means downstream phases drop their panels into
`tab_widgets[name].layout()` without touching this module.

Public surface:
* `tab_widgets: dict[str, QWidget]` — name → empty-page widget so
  later phases can fill in real content.
* `tabChanged(str)` signal — fires the tab name on selection change.
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QLabel, QTabWidget, QVBoxLayout, QWidget

from tradeview.gui.theme import colors, fonts

__all__ = ["BottomTabs"]


# Tuple drives both visible order and the phase-name hint shown
# inside each empty tab body.
_TABS: tuple[tuple[str, str], ...] = (
    ("Strategy Tester", "Phase 5"),
    ("Optimizer", "Phase 5b"),
    ("Regime Detector", "Phase 5d"),
    ("Trading", "Phase 7"),
    ("Logs", "Phase 5"),
    ("Output", "Phase 5"),
)


def _make_placeholder_body(name: str, phase: str) -> QWidget:
    """A centered 'Coming in <phase>' panel that fills the tab body."""
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    label = QLabel(f"{name} — coming in {phase}.")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setStyleSheet(
        f"""
        color: {colors.text_secondary};
        font-family: "{fonts.body.family}";
        font-size: {fonts.body.size_px}px;
        """
    )
    layout.addWidget(label, alignment=Qt.AlignmentFlag.AlignCenter)
    container.setLayout(layout)
    return container


class BottomTabs(QTabWidget):
    """Bottom tab strip for the main window."""

    tabChanged = Signal(str)  # noqa: N815 — Qt signal convention

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDocumentMode(True)
        self.setMovable(False)
        self.setTabsClosable(False)
        self.setProperty("bottomTabs", True)

        self.tab_widgets: dict[str, QWidget] = {}
        for name, phase in _TABS:
            body = _make_placeholder_body(name, phase)
            self.addTab(body, name)
            self.tab_widgets[name] = body
        # Default selection: first tab.
        self.setCurrentIndex(0)
        self.currentChanged.connect(self._on_tab_changed)

    def _on_tab_changed(self, index: int) -> None:
        text = self.tabText(index)
        if text:
            self.tabChanged.emit(text)

    # QTabWidget's default minimumSizeHint is the max of all its tab
    # pages' minimumSizeHints — OptimizerTab in particular reports
    # ~535 px, which forces the outer splitter to give bottom-tabs a
    # 569 px floor and prevents the user from dragging the splitter
    # to a smaller bottom panel. We override both hints to small
    # fixed values so the splitter is free to allocate whatever the
    # user wants; tab contents that don't fit will be clipped by
    # the tab body (callers that need scroll-on-overflow should wrap
    # their content in a QScrollArea — see _mount_phase5_tabs).
    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt API
        return QSize(0, 60)

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt API
        base = super().sizeHint()
        return QSize(base.width(), 200)
