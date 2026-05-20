"""Tests for `SideToolbar`.

The widget is small but carries the active-state convention used by
the top-level navigation rail, so we lock that down here. Visual
polish (border thickness, hover background) is enforced via the
global stylesheet — these tests assert structure and behaviour, not
pixel colours.
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from tradeview.gui.widgets import side_toolbar as side_toolbar_mod
from tradeview.gui.widgets.side_toolbar import SideToolbar


def test_toolbar_carries_expected_entries(qapp: QApplication) -> None:
    bar = SideToolbar()
    assert set(bar.entries) == {
        "strategies",
        "indicators",
        "configurations",
        "regime_detectors",
    }
    # Settings is a separate button — not a nav entry.
    assert bar.settings_button.toolTip() == "Settings"


def test_buttons_are_checkable_and_grouped_exclusive(qapp: QApplication) -> None:
    bar = SideToolbar()
    for entry in bar.entries.values():
        assert entry.button.isCheckable()
    # Group exclusivity: checking one un-checks the others.
    bar.entries["strategies"].button.setChecked(True)
    bar.entries["indicators"].button.setChecked(True)
    assert not bar.entries["strategies"].button.isChecked()
    assert bar.entries["indicators"].button.isChecked()


def test_entry_activated_fires_with_id_on_click(qapp: QApplication) -> None:
    bar = SideToolbar()
    received: list[str] = []
    bar.entryActivated.connect(received.append)
    bar.entries["regime_detectors"].button.click()
    assert received == ["regime_detectors"]


def test_set_active_is_silent(qapp: QApplication) -> None:
    bar = SideToolbar()
    received: list[str] = []
    bar.entryActivated.connect(received.append)
    bar.set_active("indicators")
    assert received == []
    assert bar.entries["indicators"].button.isChecked()


def test_set_active_with_none_clears_selection(qapp: QApplication) -> None:
    bar = SideToolbar()
    bar.set_active("strategies")
    bar.set_active(None)
    assert all(not e.button.isChecked() for e in bar.entries.values())


def test_set_active_with_unknown_id_raises(qapp: QApplication) -> None:
    bar = SideToolbar()
    with pytest.raises(ValueError, match="unknown entry"):
        bar.set_active("does-not-exist")


def test_settings_button_emits_separate_signal(qapp: QApplication) -> None:
    bar = SideToolbar()
    fired = [0]
    bar.settingsRequested.connect(lambda: fired.__setitem__(0, fired[0] + 1))
    bar.settings_button.click()
    assert fired[0] == 1
    # The settings click does not select any nav entry.
    assert all(not e.button.isChecked() for e in bar.entries.values())


def test_active_state_property_reflects_selection(qapp: QApplication) -> None:
    """The dynamic `active` property drives the QSS accent border. We
    don't assert on pixels — we assert that the property is in the
    state the stylesheet expects."""
    bar = SideToolbar()
    bar.entries["strategies"].button.click()
    assert bar.entries["strategies"].button.property("active") == "true"
    assert bar.entries["indicators"].button.property("active") == "false"


def test_stub_handler_pops_messagebox_with_phase_name(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default stub handler shows a QMessageBox naming the planned
    phase. We monkey-patch `QMessageBox.information` so the test
    doesn't actually show a dialog."""
    calls: list[tuple[str, str]] = []

    def _fake_info(parent: object, title: str, text: str) -> int:
        calls.append((title, text))
        return 0

    monkeypatch.setattr(side_toolbar_mod.QMessageBox, "information", _fake_info)
    bar = SideToolbar()
    handler = bar.stub_handler()
    handler("strategies")
    assert calls and "Phase" in calls[0][1]
