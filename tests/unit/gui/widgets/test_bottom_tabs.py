"""Tests for `BottomTabs`.

Six tabs, each empty placeholder until its phase wires real content
into ``tab_widgets[name]``. We assert structure + signal + the
dynamic property the stylesheet keys off.
"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QLabel

from tickforge.gui.widgets.bottom_tabs import BottomTabs


def test_exposes_six_named_tabs(qapp: QApplication) -> None:
    bar = BottomTabs()
    assert bar.count() == 6
    expected = {
        "Strategy Tester",
        "Optimizer",
        "Regime Detector",
        "Trading",
        "Logs",
        "Output",
    }
    actual = {bar.tabText(i) for i in range(bar.count())}
    assert actual == expected
    # tab_widgets dict is the slot-point for Phase-5+ content.
    assert set(bar.tab_widgets) == expected


def test_optimizer_tab_sits_between_strategy_tester_and_regime_detector(
    qapp: QApplication,
) -> None:
    """Plan spec: Optimizer is the 2nd tab, between Strategy Tester
    (1) and Regime Detector (3). Order matters because the visible
    tab strip suggests the workflow order to new users."""
    bar = BottomTabs()
    names = [bar.tabText(i) for i in range(bar.count())]
    st = names.index("Strategy Tester")
    op = names.index("Optimizer")
    rd = names.index("Regime Detector")
    assert st < op < rd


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
    bar.setCurrentIndex(3)  # Trading
    assert received == ["Trading"]


def test_dynamic_property_for_stylesheet(qapp: QApplication) -> None:
    bar = BottomTabs()
    assert bar.property("bottomTabs") is True
