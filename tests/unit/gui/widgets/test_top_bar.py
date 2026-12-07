"""Tests for `TopBar`.

The widget mostly composes pre-existing sub-widgets; the tests guard
the passthrough signals + the icon-action buttons and confirm the
QSS-driving dynamic properties are set.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent
from typing import Any

from PySide6.QtWidgets import QApplication

from tickforge.data.types import Timeframe
from tickforge.discovery.registry import Registry
from tickforge.gui.widgets.top_bar import TopBar


def test_passthroughs_carry_signals(qapp: QApplication) -> None:
    bar = TopBar()
    sym: list[str] = []
    tf: list[Timeframe] = []
    bar.symbolChanged.connect(sym.append)
    bar.timeframeChanged.connect(tf.append)
    bar.set_symbols(["ES", "NQ_100"])
    bar.timeframe_switch._buttons[Timeframe.M15].click()
    assert sym == ["ES"]
    assert tf == [Timeframe.M15]


def test_icon_action_buttons_emit_explicit_signals(qapp: QApplication) -> None:
    bar = TopBar()
    fired: dict[str, int] = {"i": 0, "t": 0, "r": 0}
    bar.indicatorsClicked.connect(lambda: fired.__setitem__("i", fired["i"] + 1))
    bar.testerClicked.connect(lambda: fired.__setitem__("t", fired["t"] + 1))
    bar.refreshClicked.connect(lambda: fired.__setitem__("r", fired["r"] + 1))
    bar.indicators_button.click()
    bar.tester_button.click()
    bar.refresh_button.click()
    assert fired == {"i": 1, "t": 1, "r": 1}


def test_segmented_property_set_on_timeframe_switch(qapp: QApplication) -> None:
    bar = TopBar()
    # The QSS uses `[segmented="true"]` to paint the no-gap connected
    # button look; the property must therefore be set.
    assert bar.timeframe_switch.property("segmented") is True


def test_set_discovery_result_routes_through_picker(qapp: QApplication, tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "demo.py").write_text(
        dedent(
            """
            from tickforge.strategy.base import Strategy
            class DemoStrategy(Strategy):
                version = "0.1.0"
                name = "Demo Strategy"
                def on_bar(self, ctx, bar): pass
            """
        )
    )
    result = Registry().scan(strategies_dir=sdir)
    bar = TopBar()
    received: list[str] = []
    bar.strategyChanged.connect(received.append)
    bar.set_discovery_result(result, source_dir=str(sdir))
    # The picker uses the human-readable `name`, not the class name.
    assert received == ["Demo Strategy"]
    assert bar.strategy_picker.current_strategy_name() == "Demo Strategy"


def test_top_bar_property_drives_stylesheet(qapp: QApplication) -> None:
    bar = TopBar()
    # The container widget carries `topBar="true"` so the global QSS
    # paints the background + bottom border.
    assert bar.property("topBar") is True


def test_search_field_property_is_set_on_symbol_selector(qapp: QApplication) -> None:
    bar = TopBar()
    # Stylesheet uses `[searchField="true"]` on the combo to swap
    # padding/border to the search-field look.
    assert bar.symbol_selector.property("searchField") is True


def test_current_symbol_and_timeframe_passthroughs(qapp: QApplication) -> None:
    bar = TopBar()
    assert bar.current_symbol() is None
    bar.set_symbols(["ES"])
    assert bar.current_symbol() == "ES"
    bar.set_timeframe(Timeframe.M1)
    assert bar.current_timeframe() is Timeframe.M1


def test_action_buttons_have_qta_icons(qapp: QApplication) -> None:
    bar = TopBar()
    # Smoke: no crash + icons are non-null. Pixel content is qtawesome's.
    assert not bar.indicators_button.icon().isNull()
    assert not bar.tester_button.icon().isNull()
    assert not bar.refresh_button.icon().isNull()
    _ = Any  # silence unused import in some sub-import paths
