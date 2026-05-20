"""Tests for `BottomTabs`.

Five tabs, each empty placeholder for now. We assert structure +
signal + dynamic property the stylesheet keys off.
"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QLabel

from tradeview.gui.widgets.bottom_tabs import BottomTabs


def test_exposes_five_named_tabs(qapp: QApplication) -> None:
    bar = BottomTabs()
    assert bar.count() == 5
    expected = {"Strategy Tester", "Regime Detector", "Trading", "Logs", "Output"}
    actual = {bar.tabText(i) for i in range(bar.count())}
    assert actual == expected
    # tab_widgets dict is the slot-point for Phase-5+ content.
    assert set(bar.tab_widgets) == expected


def test_placeholder_body_shows_phase_hint(qapp: QApplication) -> None:
    bar = BottomTabs()
    body = bar.tab_widgets["Strategy Tester"]
    # Phase hint lives in a child QLabel — find it generically.
    labels = body.findChildren(QLabel)
    assert labels and any("Phase" in lb.text() for lb in labels)


def test_tab_changed_signal_emits_name(qapp: QApplication) -> None:
    bar = BottomTabs()
    received: list[str] = []
    bar.tabChanged.connect(received.append)
    bar.setCurrentIndex(2)  # Trading
    assert received == ["Trading"]


def test_dynamic_property_for_stylesheet(qapp: QApplication) -> None:
    bar = BottomTabs()
    assert bar.property("bottomTabs") is True
