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
    assert win.chart_view is not None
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


def test_show_no_data_pushes_message_through_bridge(qapp: QApplication) -> None:
    """The empty-state message is rendered inside the embedded
    QWebEngineView's DOM after the JS side dispatches the
    ``set_empty_state`` command. We can't peek at the DOM from
    Python at unit-test time (no Chromium event loop spun up here),
    so we verify the bridge's chartCommand signal carries the
    expected payload."""
    win = MainWindow()
    captured: list[tuple[str, str]] = []
    win.chart_view._bridge.chartCommand.connect(  # type: ignore[attr-defined]
        lambda name, payload: captured.append((name, payload))
    )
    win._show_no_data("NQ_100", Timeframe.M5)
    win.close()
    empty_state_emits = [c for c in captured if c[0] == "set_empty_state"]
    assert empty_state_emits, "no set_empty_state command emitted"
    payload = empty_state_emits[-1][1]
    assert "NQ_100" in payload
    assert "tradeview ingest dukascopy" in payload


def test_chart_view_has_min_height_so_candles_render(qapp: QApplication) -> None:
    """Regression for the post-Phase-5c layout fix: the chart view
    must enforce a minimumHeight so the splitter can't crush it to a
    few pixels. Carried over from the old ChartPane invariant."""
    win = MainWindow()
    assert win.chart_view.minimumHeight() >= 400
    win.close()


def test_outer_splitter_chart_stack_meets_minimum_on_show(qapp: QApplication) -> None:
    """Regression for the layout fix: with clean QSettings + a normal-
    sized window the chart-stack must clear the chart-view minimum
    height after show."""
    win = MainWindow()
    win.resize(1400, 900)
    win.show()
    qapp.processEvents()
    try:
        assert win.chart_view.height() >= 400, (
            f"chart-view got only {win.chart_view.height()}px — would be unusable"
        )
        # Bottom-tabs respects its cap so it doesn't grow to eat the
        # whole window when the user has a tall monitor.
        assert win.bottom_tabs.height() <= 400
    finally:
        win.close()


def test_bottom_tabs_max_height_caps_dominant_sizehint(qapp: QApplication) -> None:
    """Regression for BUG B: BottomTabs (esp. OptimizerTab) has a huge
    natural sizeHint that crushed the chart-stack. A maximumHeight cap
    keeps the outer splitter's 70/30 honest at every window size."""
    win = MainWindow()
    assert win.bottom_tabs.maximumHeight() <= 400
    win.close()


def _wipe_main_window_settings() -> None:
    """Clean QSettings to insulate a test from prior-session state."""
    from PySide6.QtCore import QSettings  # noqa: PLC0415

    s = QSettings("TradeView", "TradeView")
    for key in (
        "MainWindow/geometry",
        "MainWindow/state",
        "MainWindow/splitter",
        "MainWindow/sidebar_splitter",
        "MainWindow/outer_splitter",
        "MainWindow/bottomTabsCollapsed",
        "MainWindow/sideToolbarCollapsed",
    ):
        s.remove(key)
    s.sync()


def test_toggle_bottom_tabs_hides_and_restores_size(qapp: QApplication) -> None:
    """BUG C: clicking the bottom-tabs toggle hides the panel and
    reclaims its vertical space for the chart-stack. Toggling again
    restores the previous split."""
    _wipe_main_window_settings()
    win = MainWindow()
    win.resize(1400, 900)
    win.show()
    qapp.processEvents()
    try:
        # Default = expanded; toggle collapsed.
        before = win._outer_splitter.sizes()  # type: ignore[attr-defined]
        assert before[1] > 0
        win.top_bar.bottom_tabs_toggle.toggle()
        qapp.processEvents()
        assert not win.bottom_tabs.isVisible()
        collapsed_sizes = win._outer_splitter.sizes()  # type: ignore[attr-defined]
        assert collapsed_sizes[1] == 0
        # Toggle back — restored.
        win.top_bar.bottom_tabs_toggle.toggle()
        qapp.processEvents()
        assert win.bottom_tabs.isVisible()
    finally:
        win.close()


def test_toggle_side_toolbar_hides_and_restores(qapp: QApplication) -> None:
    """BUG C: side toolbar toggle hides the icon rail entirely."""
    _wipe_main_window_settings()
    win = MainWindow()
    win.resize(1400, 900)
    win.show()
    qapp.processEvents()
    try:
        assert win.side_toolbar.isVisible()
        win.top_bar.side_toolbar_toggle.toggle()
        qapp.processEvents()
        assert not win.side_toolbar.isVisible()
        win.top_bar.side_toolbar_toggle.toggle()
        qapp.processEvents()
        assert win.side_toolbar.isVisible()
    finally:
        win.close()


def test_collapse_state_persists_via_qsettings(qapp: QApplication) -> None:
    """Collapse flags round-trip through QSettings so the next launch
    opens with the same layout."""
    _wipe_main_window_settings()
    try:
        win = MainWindow()
        win.show()
        qapp.processEvents()
        # Collapse both panels, save geometry, close.
        win.top_bar.bottom_tabs_toggle.toggle()
        win.top_bar.side_toolbar_toggle.toggle()
        qapp.processEvents()
        win._save_geometry()  # type: ignore[attr-defined]
        win.close()

        # Re-open: collapsed state should be restored.
        win2 = MainWindow()
        win2.show()
        qapp.processEvents()
        try:
            assert not win2.bottom_tabs.isVisible()
            assert not win2.side_toolbar.isVisible()
        finally:
            win2.close()
    finally:
        _wipe_main_window_settings()


def test_restore_geometry_overrides_tiny_chart_stack(qapp: QApplication, tmp_path: Path) -> None:
    """Regression for BUG B: if a prior session left the outer splitter
    in a state where the chart-stack got < 300 px, restore_geometry must
    defensively re-set the 70/30 default — otherwise the GUI opens with
    a crushed chart."""
    from PySide6.QtCore import QSettings  # noqa: PLC0415

    s = QSettings("TradeView", "TradeView")
    # Save fake state where chart-stack got 50 px and bottom-tabs got 850.
    # Use a fresh QSplitter to produce a valid `saveState()` blob with
    # the desired sizes — that way restoreState() actually returns True
    # on the real outer_splitter.
    from PySide6.QtCore import Qt as QtCore  # noqa: PLC0415
    from PySide6.QtWidgets import QSplitter, QWidget  # noqa: PLC0415

    blob_splitter = QSplitter(QtCore.Orientation.Vertical)
    blob_splitter.addWidget(QWidget())
    blob_splitter.addWidget(QWidget())
    blob_splitter.setSizes([50, 850])
    s.setValue("MainWindow/outer_splitter", blob_splitter.saveState())
    s.sync()

    try:
        win = MainWindow()
        win.resize(1400, 900)
        win.show()
        qapp.processEvents()
        # After restore + defensive override + show, sizes[0] must be
        # the override's ~70% allocation, not the saved 50 px.
        sizes = win._outer_splitter.sizes()  # type: ignore[attr-defined]
        assert sizes[0] >= 300, f"chart-stack crushed to {sizes[0]}px after restore"
        win.close()
    finally:
        s.remove("MainWindow/outer_splitter")
        s.sync()
