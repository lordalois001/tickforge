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


def test_stub_handler_pops_entry_stub_message(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default stub handler shows a QMessageBox containing the
    entry's ``stub_message`` verbatim. We monkey-patch
    `QMessageBox.information` so the test doesn't actually show a
    dialog."""
    calls: list[tuple[str, str]] = []

    def _fake_info(parent: object, title: str, text: str) -> int:
        calls.append((title, text))
        return 0

    monkeypatch.setattr(side_toolbar_mod.QMessageBox, "information", _fake_info)
    bar = SideToolbar()
    handler = bar.stub_handler()
    handler("strategies")
    assert calls
    title, text = calls[0]
    assert title == "Strategy Library"
    # The message must be exactly the entry's stub_message — that's the
    # one place the human-readable text lives. Lock the value here so a
    # silent rewording shows up in review.
    assert text == bar.entries["strategies"].stub_message


def test_entry_stub_messages_dont_carry_stale_phase_labels(qapp: QApplication) -> None:
    """Regression guard for the post-Phase-5c label drift: the side
    rail used to advertise its entries as "coming in Phase 5" (or 5b)
    even after those phases shipped — Strategy-Tester landed as a
    bottom-tab, Optimizer landed as a bottom-tab, so the side panels
    were never built. The stub messages now point users at the
    bottom-tab equivalents and only mention a future phase for
    features that genuinely haven't shipped yet (Configurations
    templates → 5e, Regime Detectors → 5e, side panels → 8)."""
    bar = SideToolbar()
    msgs = {entry_id: entry.stub_message for entry_id, entry in bar.entries.items()}
    assert "Strategy Tester bottom-tab" in msgs["strategies"]
    assert "Phase 8" in msgs["strategies"]
    assert "Strategy code" in msgs["indicators"]
    assert "Phase 8" in msgs["indicators"]
    assert "Optimizer bottom-tab" in msgs["configurations"]
    assert "Phase 5e" in msgs["configurations"]
    assert "Phase 5e" in msgs["regime_detectors"]
    # No entry should still claim Phase 5 / 5a / 5b / 5c / 5d
    # (everything ≤ 5c is already shipped or renumbered).
    for entry_id, msg in msgs.items():
        for stale in (
            "Phase 5.",  # bare "Phase 5" followed by sentence end
            "Phase 5,",
            "Phase 5b",
            "Phase 5c",
            "Phase 5d",
        ):
            assert stale not in msg, f"entry {entry_id!r} carries stale label: {stale!r}"
