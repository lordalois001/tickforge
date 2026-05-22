"""Left-edge vertical icon toolbar.

A skinny vertical strip on the left of the main window that hosts the
top-level navigation: Strategies, Indicators, Configurations, Regime
Detectors, plus a Settings button anchored to the bottom. Each entry
is an icon-only `QToolButton` styled to match the dark theme; the
buttons are checkable and grouped exclusively so the active one shows
the accent highlight on its left edge (set via the `active="true"`
dynamic property which the global stylesheet picks up).

As of Phase 5c the entries are still scaffolding — clicking opens a stub
`QMessageBox` naming the phase the real panel ships in. The side
toolbar's *layout*, *spacing*, and *active-state styling* are the
contract this widget locks in; the panels themselves slot in later.

Public surface:
* `entryActivated(str)` signal — fires on any nav-button check with
  the entry's id (`"strategies"`, `"indicators"`, …). Settings is
  routed separately (`settingsRequested` signal) because it doesn't
  toggle a left-rail page.
"""

from __future__ import annotations

from collections.abc import Callable

import qtawesome as qta
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QMessageBox,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QWidget,
)

from tradeview.gui.theme import colors

__all__ = ["SideToolbar", "SideToolbarEntry"]

# Tuple drives both the visual order and the entry ids that show up on
# `entryActivated`. Keep this list small — the side rail is the
# top-level navigation, not a Swiss-Army knife.
#
# The fourth field is the stub message shown when the side-panel for
# this entry hasn't been built yet. It was previously a bare phase
# label ("Phase 5") that drifted out-of-sync each time a phase landed
# without actually delivering the side-panel for these entries (Phase 5
# shipped Strategy-Tester as a *bottom-tab*, Phase 5b shipped Optimizer
# as a *bottom-tab*, etc.). Putting the full message in the tuple makes
# the source of truth explicit and immune to renumberings.
_ENTRIES: tuple[tuple[str, str, str, str], ...] = (
    # (entry_id, mdi-icon-name, tooltip, stub_message)
    (
        "strategies",
        "mdi.code-tags",
        "Strategy Library",
        "Strategy Library — currently available as the Strategy Tester "
        "bottom-tab. Dedicated side panel planned for Phase 8.",
    ),
    (
        "indicators",
        "mdi.chart-bell-curve-cumulative",
        "Indicators",
        "Indicators — currently configured via Strategy code. Dedicated "
        "browser planned for Phase 8.",
    ),
    (
        "configurations",
        "mdi.folder-cog-outline",
        "Backtest Configurations",
        "Backtest Configurations — currently the Optimizer bottom-tab. "
        "Saved templates planned for Phase 5e.",
    ),
    (
        "regime_detectors",
        "mdi.chart-timeline-variant",
        "Regime Detectors",
        "Regime Detectors — coming in Phase 5e.",
    ),
)


class SideToolbarEntry:
    """A single icon button. Public so callers can subclass behaviour
    later, but the public API today is just `id` and `button`."""

    __slots__ = ("button", "id", "stub_message", "tooltip")

    def __init__(
        self, *, entry_id: str, button: QToolButton, tooltip: str, stub_message: str
    ) -> None:
        self.id = entry_id
        self.button = button
        self.tooltip = tooltip
        self.stub_message = stub_message


class SideToolbar(QToolBar):
    """Vertical icon toolbar pinned to the left edge of the main
    window. 48 px wide, theme-themed, fixed orientation."""

    entryActivated = Signal(str)  # noqa: N815 — Qt signal convention
    settingsRequested = Signal()  # noqa: N815

    WIDTH_PX = 48
    ICON_PX = 22

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Side", parent)
        self.setObjectName("SideToolbar")
        self.setOrientation(Qt.Orientation.Vertical)
        self.setMovable(False)
        self.setFloatable(False)
        self.setIconSize(QSize(self.ICON_PX, self.ICON_PX))
        self.setFixedWidth(self.WIDTH_PX)
        # Dynamic property used by the global stylesheet to draw the
        # side-rail background distinct from the toolbar default.
        self.setProperty("sidebar", True)

        self.entries: dict[str, SideToolbarEntry] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.buttonClicked.connect(self._on_nav_clicked)

        for entry_id, icon_name, tooltip, stub_message in _ENTRIES:
            btn = self._make_nav_button(entry_id, icon_name, tooltip)
            self._group.addButton(btn)
            self.addWidget(btn)
            self.entries[entry_id] = SideToolbarEntry(
                entry_id=entry_id,
                button=btn,
                tooltip=tooltip,
                stub_message=stub_message,
            )

        # Spacer pushes the Settings button to the bottom.
        spacer = QWidget(self)
        spacer.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        self.addWidget(spacer)

        self.settings_button = self._make_nav_button(
            "settings", "mdi.cog-outline", "Settings", checkable=False
        )
        self.settings_button.clicked.connect(self.settingsRequested.emit)
        self.addWidget(self.settings_button)

    # ─── public API ──────────────────────────────────────────────────

    def set_active(self, entry_id: str | None) -> None:
        """Programmatically set the active entry without emitting the
        signal. `None` clears the selection (no entry highlighted)."""
        self._group.blockSignals(True)
        try:
            if entry_id is None:
                checked = self._group.checkedButton()
                if checked is not None:
                    self._group.setExclusive(False)
                    checked.setChecked(False)
                    self._group.setExclusive(True)
            else:
                entry = self.entries.get(entry_id)
                if entry is None:
                    raise ValueError(
                        f"SideToolbar: unknown entry {entry_id!r}, known: {sorted(self.entries)}"
                    )
                entry.button.setChecked(True)
        finally:
            self._group.blockSignals(False)
        self._sync_active_props()

    def stub_handler(self, message_box_owner: QWidget | None = None) -> Callable[[str], None]:
        """Return a handler suitable for `entryActivated.connect(...)`
        that pops the entry's ``stub_message`` in a QMessageBox.

        Decoupled from the toolbar itself so the host (MainWindow) can
        substitute real panel-opening later without touching this
        module."""

        def _handle(entry_id: str) -> None:
            entry = self.entries.get(entry_id)
            if entry is None:
                return
            QMessageBox.information(
                message_box_owner or self,
                entry.tooltip,
                entry.stub_message,
            )

        return _handle

    # ─── internals ───────────────────────────────────────────────────

    def _make_nav_button(
        self,
        entry_id: str,
        icon_name: str,
        tooltip: str,
        *,
        checkable: bool = True,
    ) -> QToolButton:
        btn = QToolButton(self)
        btn.setIcon(self._themed_icon(icon_name))
        btn.setIconSize(QSize(self.ICON_PX, self.ICON_PX))
        btn.setToolTip(tooltip)
        btn.setCheckable(checkable)
        btn.setAutoRaise(True)
        btn.setProperty("sidebarButton", True)
        btn.setProperty("entryId", entry_id)
        # Square button — width matches the toolbar to keep icons centred.
        btn.setFixedSize(self.WIDTH_PX, self.WIDTH_PX)
        return btn

    @staticmethod
    def _themed_icon(name: str) -> QIcon:
        """Return a qtawesome icon coloured for our dark theme.

        Colour swap (active-state) is driven by the stylesheet, not by
        a second icon — qtawesome can't repaint dynamically, but the
        text-secondary base reads cleanly on both hover and active
        backgrounds.
        """
        icon: QIcon = qta.icon(
            name,
            color=colors.text_secondary,
            color_active=colors.accent_primary,
        )
        return icon

    def _on_nav_clicked(self, button: QToolButton) -> None:
        # Make sure the dynamic `active` property is up-to-date BEFORE
        # we emit, so any listener that queries the toolbar's state
        # sees the new selection.
        self._sync_active_props()
        entry_id = button.property("entryId")
        if isinstance(entry_id, str):
            self.entryActivated.emit(entry_id)

    def _sync_active_props(self) -> None:
        """Push the checked-state into a dynamic property so the
        stylesheet can paint the accent border on the active entry."""
        checked = self._group.checkedButton()
        for entry in self.entries.values():
            is_active = entry.button is checked
            entry.button.setProperty("active", "true" if is_active else "false")
            # Force re-polish so QSS picks up the new property value.
            entry.button.style().unpolish(entry.button)
            entry.button.style().polish(entry.button)
