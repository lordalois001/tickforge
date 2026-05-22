"""Top toolbar with search field, timeframe segmented control, action icons.

The Phase-4 toolbar was a flat strip of labels + dropdowns. This
widget restructures it into the TradingView vocabulary:

    [ SymbolSearch ]  │  [ M1 │ M5 │ M15 ]  │  [ StrategyPicker ]  ─── spacer ───  [ ⚡ ⚙ ↻ ]

* Symbol search: an editable combobox with a magnifier glyph inside,
  populated via `set_symbols()`. Behaves identically to Phase-4's
  `SymbolSelector` from a signal POV.
* Timeframe: three segmented buttons (no gap, connected look), the
  same `TimeframeSwitch` widget but flagged so the global stylesheet
  paints it as a connected control.
* Strategy: the existing `StrategyPicker`.
* Action icons: indicator-toggle stub, strategy-tester stub, refresh.
  All are qtawesome icons with tooltips. Each click is an explicit
  signal — MainWindow wires them.

Public signals:
* `symbolChanged(str)`, `timeframeChanged(Timeframe)`,
  `strategyChanged(str)` — fired by the embedded sub-widgets.
* `refreshClicked()`, `indicatorsClicked()`, `testerClicked()` —
  for the icon actions. The two stubs route to a "Coming in Phase X"
  QMessageBox when MainWindow hooks them; the refresh emits straight
  through to the reload handler.
"""

from __future__ import annotations

import qtawesome as qta
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from tradeview.data.types import Timeframe
from tradeview.discovery.registry import DiscoveryResult
from tradeview.gui.theme import colors, spacing
from tradeview.gui.widgets.strategy_picker import StrategyPicker
from tradeview.gui.widgets.symbol_selector import SymbolSelector
from tradeview.gui.widgets.timeframe_switch import TimeframeSwitch

__all__ = ["TopBar"]


def _make_divider() -> QFrame:
    """Subtle vertical separator between sections."""
    line = QFrame()
    line.setFrameShape(QFrame.Shape.VLine)
    line.setFrameShadow(QFrame.Shadow.Plain)
    line.setStyleSheet(f"color: {colors.border_subtle};")
    line.setFixedWidth(1)
    return line


class TopBar(QWidget):
    """The Phase-4-UI top toolbar."""

    symbolChanged = Signal(str)  # noqa: N815 — Qt signal convention
    timeframeChanged = Signal(Timeframe)  # noqa: N815
    strategyChanged = Signal(str)  # noqa: N815
    refreshClicked = Signal()  # noqa: N815
    indicatorsClicked = Signal()  # noqa: N815
    testerClicked = Signal()  # noqa: N815
    # Layout-collapse toggles (Phase 5c-followup). Fired with the *new*
    # collapsed-state — True = panel hidden, False = panel visible.
    sideToolbarToggled = Signal(bool)  # noqa: N815
    bottomTabsToggled = Signal(bool)  # noqa: N815

    ICON_PX = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TopBar")
        self.setProperty("topBar", True)

        self.symbol_selector = SymbolSelector()
        self.symbol_selector.setMinimumWidth(220)
        self.symbol_selector.symbolChanged.connect(self.symbolChanged)

        self.timeframe_switch = TimeframeSwitch()
        # Flag so the stylesheet can paint the segmented look.
        self.timeframe_switch.setProperty("segmented", True)
        self.timeframe_switch.timeframeChanged.connect(self.timeframeChanged)

        self.strategy_picker = StrategyPicker()
        self.strategy_picker.setMinimumWidth(220)
        self.strategy_picker.strategyChanged.connect(self.strategyChanged)

        self.indicators_button = self._icon_button(
            "mdi.chart-bell-curve-cumulative",
            tooltip="Add / configure indicators (Phase 5)",
        )
        self.indicators_button.clicked.connect(self.indicatorsClicked)
        self.tester_button = self._icon_button(
            "mdi.test-tube",
            tooltip="Run strategy tester (Phase 5)",
        )
        self.tester_button.clicked.connect(self.testerClicked)
        self.refresh_button = self._icon_button(
            "mdi.refresh",
            tooltip="Refresh data",
        )
        self.refresh_button.clicked.connect(self.refreshClicked)
        # Panel-toggle buttons — checkable so the icon's pressed-state
        # reflects whether the panel is currently collapsed.
        self.side_toolbar_toggle = self._icon_button(
            "mdi.dock-left",
            tooltip="Toggle left sidebar (Ctrl+Alt+B)",
            checkable=True,
        )
        self.side_toolbar_toggle.toggled.connect(self.sideToolbarToggled)
        self.bottom_tabs_toggle = self._icon_button(
            "mdi.dock-bottom",
            tooltip="Toggle bottom panel (Ctrl+B)",
            checkable=True,
        )
        self.bottom_tabs_toggle.toggled.connect(self.bottomTabsToggled)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(spacing.md, spacing.sm, spacing.md, spacing.sm)
        layout.setSpacing(spacing.sm)
        layout.addWidget(self.symbol_selector)
        layout.addWidget(_make_divider())
        layout.addWidget(self.timeframe_switch)
        layout.addWidget(_make_divider())
        layout.addWidget(self.strategy_picker)
        # Stretchy spacer pushes the icon actions to the right.
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(spacer)
        layout.addWidget(self.indicators_button)
        layout.addWidget(self.tester_button)
        layout.addWidget(_make_divider())
        layout.addWidget(self.side_toolbar_toggle)
        layout.addWidget(self.bottom_tabs_toggle)
        layout.addWidget(_make_divider())
        layout.addWidget(self.refresh_button)
        self.setLayout(layout)

    # ─── panel-collapse state ───────────────────────────────────────

    def set_side_toolbar_collapsed(self, collapsed: bool) -> None:
        """Sync the toggle button's checked state without re-firing the
        signal. Used by MainWindow to reflect the persisted state on
        startup."""
        blocker = self.side_toolbar_toggle.blockSignals(True)
        try:
            self.side_toolbar_toggle.setChecked(collapsed)
        finally:
            self.side_toolbar_toggle.blockSignals(blocker)

    def set_bottom_tabs_collapsed(self, collapsed: bool) -> None:
        """Same as ``set_side_toolbar_collapsed`` but for the bottom-tabs
        toggle."""
        blocker = self.bottom_tabs_toggle.blockSignals(True)
        try:
            self.bottom_tabs_toggle.setChecked(collapsed)
        finally:
            self.bottom_tabs_toggle.blockSignals(blocker)

    # ─── public passthroughs ────────────────────────────────────────

    def set_symbols(self, symbols: list[str]) -> None:
        self.symbol_selector.set_symbols(symbols)

    def set_timeframe(self, tf: Timeframe) -> None:
        self.timeframe_switch.set_timeframe(tf)

    def set_discovery_result(self, result: DiscoveryResult, source_dir: str) -> None:
        self.strategy_picker.set_discovery_result(result, source_dir=source_dir)

    def current_symbol(self) -> str | None:
        return self.symbol_selector.current_symbol()

    def current_timeframe(self) -> Timeframe:
        return self.timeframe_switch.current_timeframe()

    # ─── internals ──────────────────────────────────────────────────

    def _icon_button(
        self,
        icon_name: str,
        *,
        tooltip: str,
        checkable: bool = False,
    ) -> QToolButton:
        btn = QToolButton(self)
        btn.setIcon(qta.icon(icon_name, color=colors.text_secondary))
        btn.setIconSize(QSize(self.ICON_PX, self.ICON_PX))
        btn.setToolTip(tooltip)
        btn.setAutoRaise(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setProperty("topBarButton", True)
        btn.setFixedSize(32, 32)
        if checkable:
            btn.setCheckable(True)
        return btn
