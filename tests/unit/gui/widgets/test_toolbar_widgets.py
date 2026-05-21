"""Tests for the three toolbar widgets:

* `SymbolSelector` (empty state + populated state + signal)
* `TimeframeSwitch` (default + change + invalid timeframe rejection)
* `StrategyPicker` (empty state + populated state + tooltip carries
  description / version)
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox

from tradeview.data.types import Timeframe
from tradeview.discovery.registry import DiscoveryResult, Registry
from tradeview.gui.widgets.strategy_picker import StrategyPicker
from tradeview.gui.widgets.symbol_selector import (
    EMPTY_PLACEHOLDER as SYM_EMPTY,
)
from tradeview.gui.widgets.symbol_selector import SymbolSelector
from tradeview.gui.widgets.timeframe_switch import TimeframeSwitch

# ─── SymbolSelector ────────────────────────────────────────────────────────


def test_symbol_selector_starts_in_empty_state(qapp: QApplication) -> None:
    sel = SymbolSelector()
    # The combo is editable; the placeholder lives on the line edit.
    # The internal item carries the explicit empty-state string so
    # screen-readers / future code can detect it.
    assert sel.itemText(0) == SYM_EMPTY
    assert sel.isEnabled() is False
    assert "tradeview symbols add" in sel.toolTip()
    assert sel.current_symbol() is None
    line_edit = sel.lineEdit()
    assert line_edit is not None
    assert line_edit.placeholderText() == "Search symbol…"


def test_symbol_selector_populates_and_emits(qapp: QApplication) -> None:
    sel = SymbolSelector()
    received: list[str] = []
    sel.symbolChanged.connect(received.append)
    sel.set_symbols(["ES", "NQ_100"])
    assert sel.isEnabled()
    assert sel.toolTip() == ""
    assert sel.current_symbol() == "ES"
    assert received == ["ES"]


def test_symbol_selector_user_change_emits(qapp: QApplication) -> None:
    sel = SymbolSelector()
    sel.set_symbols(["ES", "NQ_100"])
    received: list[str] = []
    sel.symbolChanged.connect(received.append)
    sel.setCurrentText("NQ_100")
    assert received == ["NQ_100"]


def test_symbol_selector_is_searchable(qapp: QApplication) -> None:
    """Editable combo with NoInsert + substring completer means the
    user can type into the field but partial matches do NOT spawn
    bogus `symbolChanged` emissions or stick a typo into the list."""
    sel = SymbolSelector()
    assert sel.isEditable()
    assert sel.insertPolicy() == QComboBox.InsertPolicy.NoInsert
    completer = sel.completer()
    assert completer is not None
    sel.set_symbols(["ES", "NQ_100", "EUR_USD"])
    received: list[str] = []
    sel.symbolChanged.connect(received.append)
    line_edit = sel.lineEdit()
    assert line_edit is not None
    # Programmatic partial type — does NOT emit because the value
    # isn't yet one of the known symbols.
    line_edit.setText("NQ")
    assert "NQ" not in received
    # Completing to a known symbol DOES emit.
    line_edit.setText("NQ_100")
    assert received[-1] == "NQ_100"


def test_symbol_selector_empty_set_returns_to_placeholder(qapp: QApplication) -> None:
    sel = SymbolSelector()
    sel.set_symbols(["ES"])
    sel.set_symbols([])
    assert sel.itemText(0) == SYM_EMPTY
    assert sel.isEnabled() is False
    assert sel.current_symbol() is None


# ─── TimeframeSwitch ───────────────────────────────────────────────────────


def test_timeframe_switch_defaults_to_m5(qapp: QApplication) -> None:
    sw = TimeframeSwitch()
    assert sw.current_timeframe() is Timeframe.M5


def test_timeframe_switch_emits_on_set_via_button(qapp: QApplication) -> None:
    sw = TimeframeSwitch()
    received: list[Timeframe] = []
    sw.timeframeChanged.connect(received.append)
    # Simulate a button click — clicking() actually toggles state +
    # emits the buttonClicked signal of the QButtonGroup.
    sw._buttons[Timeframe.M15].click()  # type: ignore[union-attr]
    assert received == [Timeframe.M15]
    assert sw.current_timeframe() is Timeframe.M15


def test_timeframe_switch_set_timeframe_is_silent(qapp: QApplication) -> None:
    sw = TimeframeSwitch()
    received: list[Timeframe] = []
    sw.timeframeChanged.connect(received.append)
    sw.set_timeframe(Timeframe.M1)
    assert received == []  # set_timeframe is programmatic, not user-driven
    assert sw.current_timeframe() is Timeframe.M1


def test_timeframe_switch_rejects_invalid(qapp: QApplication) -> None:
    sw = TimeframeSwitch()
    with pytest.raises(ValueError, match="not one of"):
        sw.set_timeframe(Timeframe.S1)


# ─── StrategyPicker ────────────────────────────────────────────────────────


def test_strategy_picker_starts_in_empty_state(qapp: QApplication) -> None:
    p = StrategyPicker()
    text = p.currentText()
    assert "No strategies" in text
    assert "Refresh" in text  # actionable hint as per the empty-state spec
    assert p.isEnabled() is False
    assert p.current_strategy_name() is None


def test_strategy_picker_populates_from_discovery(qapp: QApplication, tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "alpha.py").write_text(
        dedent(
            """
            from tradeview.strategy.base import Strategy
            class AlphaStrategy(Strategy):
                version = "1.2.3"
                description = "Long when fast crosses slow."
                def on_bar(self, ctx, bar): pass
            """
        )
    )
    result = Registry().scan(strategies_dir=sdir)
    assert "AlphaStrategy" in result.strategies

    p = StrategyPicker()
    received: list[str] = []
    p.strategyChanged.connect(received.append)
    p.set_discovery_result(result, source_dir=str(sdir))
    assert p.isEnabled()
    assert p.current_strategy_name() == "AlphaStrategy"
    assert received == ["AlphaStrategy"]
    # Tooltip carries description + version (item-level, role 3).
    tooltip: Any = p.itemData(0, Qt.ItemDataRole.ToolTipRole)
    assert isinstance(tooltip, str)
    assert "AlphaStrategy" in tooltip
    assert "Long when fast crosses slow." in tooltip
    assert "v1.2.3" in tooltip


def test_strategy_picker_empty_discovery_returns_to_placeholder(
    qapp: QApplication,
) -> None:
    p = StrategyPicker()
    p.set_discovery_result(DiscoveryResult(), source_dir="/some/dir")
    assert "No strategies" in p.currentText()
    assert "/some/dir" in p.currentText()
    assert p.isEnabled() is False
    assert "/some/dir" in p.toolTip()
    assert p.current_strategy_name() is None


def test_strategy_picker_uses_name_attribute_over_class_name(
    qapp: QApplication, tmp_path: Path
) -> None:
    """A strategy with a human-readable `name` class attribute shows
    that name in the dropdown, not the raw class name."""
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "human.py").write_text(
        dedent(
            """
            from tradeview.strategy.base import Strategy
            class HumanReadableStrategy(Strategy):
                version = "0.1.0"
                name = "SMA Crossover (20/50)"
                description = "Long on golden cross, flat on death cross."
                def on_bar(self, ctx, bar): pass
            """
        )
    )
    result = Registry().scan(strategies_dir=sdir)
    p = StrategyPicker()
    p.set_discovery_result(result, source_dir=str(sdir))
    assert p.itemText(0) == "SMA Crossover (20/50)"
    # current_strategy_name returns whatever the dropdown shows — the
    # human-readable label, not the class identifier.
    assert p.current_strategy_name() == "SMA Crossover (20/50)"
