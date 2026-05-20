"""Smoke tests for `MainWindow`.

We don't run the async-reload here (that needs a live DB and a qasync
event loop) — we just verify the window can be constructed, the
expected child widgets exist, the menu has the expected actions, and
QSettings round-trips geometry without crashing.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from tradeview.data.types import Timeframe
from tradeview.gui.main_window import MainWindow


def test_construction_yields_expected_widget_tree(qapp: QApplication) -> None:
    win = MainWindow()
    assert win.windowTitle() == "TradeView"
    # Toolbar children are present.
    assert win.symbol_selector is not None
    assert win.timeframe_switch is not None
    assert win.strategy_picker is not None
    assert win.refresh_button is not None
    # Central panes.
    assert win.chart_pane is not None
    assert win.volume_pane is not None
    win.close()


def test_native_menubar_is_hidden(qapp: QApplication) -> None:
    """Phase-4-UI hides the native menubar; the same actions now live
    in the Settings popup off the side toolbar (Quit, Fullscreen,
    Toggle Volume Pane, About)."""
    win = MainWindow()
    assert win.menuBar().isHidden()
    # The side toolbar exposes its Settings button as the entry point
    # for those actions.
    assert win.side_toolbar.settings_button is not None
    win.close()


def test_strategies_dir_populates_picker(qapp: QApplication, tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    (sdir / "demo.py").write_text(
        "from tradeview.strategy.base import Strategy\n"
        "class DemoStrategy(Strategy):\n"
        "    version = '0.1.0'\n"
        "    description = 'demo'\n"
        "    def on_bar(self, ctx, bar): pass\n"
    )
    win = MainWindow(strategies_dir=sdir)
    win._populate_strategies()
    assert "DemoStrategy" in win._discovered_strategies
    assert win.strategy_picker.current_strategy_name() == "DemoStrategy"
    win.close()


def test_no_strategies_dir_keeps_empty_state(qapp: QApplication) -> None:
    win = MainWindow(strategies_dir=None)
    # With no dir we never call discovery — picker stays in its
    # constructed empty state.
    assert win.strategy_picker.current_strategy_name() is None
    win.close()


def test_show_no_data_renders_helpful_message(qapp: QApplication) -> None:
    win = MainWindow()
    win._show_no_data("NQ_100", Timeframe.M5)
    text = win.chart_pane._empty_label.text()
    assert "NQ_100" in text
    assert "tradeview ingest dukascopy" in text
    win.close()
