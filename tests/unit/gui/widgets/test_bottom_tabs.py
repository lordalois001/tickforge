"""Tests for `BottomTabs`: Results and Optimizer."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from tickforge.gui.widgets.bottom_tabs import BottomTabs


def test_exposes_results_then_optimizer(qapp: QApplication) -> None:
    bar = BottomTabs()
    assert [bar.tabText(i) for i in range(bar.count())] == ["Results", "Optimizer"]
    assert set(bar.tab_widgets) == {"Results", "Optimizer"}


def test_tab_changed_signal_emits_name(qapp: QApplication) -> None:
    bar = BottomTabs()
    received: list[str] = []
    bar.tabChanged.connect(received.append)
    bar.setCurrentIndex(1)
    assert received == ["Optimizer"]


def test_dynamic_property_for_stylesheet(qapp: QApplication) -> None:
    bar = BottomTabs()
    assert bar.property("bottomTabs") is True
