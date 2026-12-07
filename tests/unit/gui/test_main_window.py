"""Smoke tests for `MainWindow`.

We don't run the async-reload here (that needs a live DB and a qasync
event loop) — we just verify the window can be constructed, the
expected child widgets exist, the menu has the expected actions, and
QSettings round-trips geometry without crashing.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from tickforge.data.types import Timeframe
from tickforge.gui.main_window import MainWindow


def test_construction_yields_expected_widget_tree(qapp: QApplication) -> None:
    win = MainWindow()
    assert win.windowTitle() == "TickForge"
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
        "from tickforge.strategy.base import Strategy\n"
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


def test_params_box_min_size_stable_when_many_param_strategy_selected(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Regression: selecting a strategy with many params (e.g.
    AsiaFakeout's 13 IntParam/FloatParam fields) used to push the
    sidebar params_box's minimumSizeHint up to ~(260, 600+) — which
    propagated into the sidebar splitter and the outer splitter as
    a floor, freezing both. After wrapping the form in a QScrollArea
    the params_box hint must stay stable regardless of how many
    fields the editor renders."""
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    # 13-param strategy mirroring AsiaFakeout's profile.
    fields = "\n    ".join(
        f"p{i} = IntParam(default=1, low=0, high=100, step=1)" for i in range(13)
    )
    (sdir / "big.py").write_text(
        "from tickforge.strategy.base import Strategy\n"
        "from tickforge.optimization.params import IntParam\n"
        "class BigStrategy(Strategy):\n"
        "    version = '0.1.0'\n"
        "    description = 'big'\n"
        f"    {fields}\n"
        "    def on_bar(self, ctx, bar): pass\n"
    )
    win = MainWindow(strategies_dir=sdir)
    win.resize(1400, 900)
    win.show()
    qapp.processEvents()
    try:
        win._populate_strategies()
        before_h = win._params_box.minimumSizeHint().height()  # type: ignore[attr-defined]
        win._on_strategy_changed("BigStrategy")  # type: ignore[attr-defined]
        qapp.processEvents()
        after_h = win._params_box.minimumSizeHint().height()  # type: ignore[attr-defined]
        # The hint should not balloon when the editor is mounted —
        # 50 px tolerance covers QGroupBox title-bar variation.
        assert after_h <= before_h + 50, (
            f"params_box minSizeHint grew {before_h} → {after_h} after "
            "mounting a 13-param editor — the QScrollArea is not absorbing "
            "the inner form's natural size"
        )
    finally:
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
    assert "tickforge ingest dukascopy" in payload


def test_chart_view_has_min_height_so_candles_render(qapp: QApplication) -> None:
    """The chart view enforces a small but non-trivial minimumHeight
    so a fat-fingered splitter drag can't crush it to a few pixels.
    The minimum is intentionally permissive (~120 px) so the user can
    still pull the bottom panel up to ~70% of the window when editing
    a long strategy-parameter form."""
    win = MainWindow()
    assert 80 <= win.chart_view.minimumHeight() <= 200
    win.close()


def test_outer_splitter_chart_stack_dominates_on_default_show(qapp: QApplication) -> None:
    """With clean QSettings the chart-stack starts noticeably taller
    than the bottom-tabs panel (the ~70/30 default). After the
    user-resizable refactor we no longer assert an absolute pixel
    bound for the bottom panel — only that the chart is dominant by
    default. The user can still drag either direction freely."""
    win = MainWindow()
    win.resize(1400, 900)
    win.show()
    qapp.processEvents()
    try:
        chart_h = win.chart_view.height()
        bottom_h = win.bottom_tabs.height()
        assert chart_h > bottom_h, (
            f"chart-stack ({chart_h}px) must dominate bottom-tabs ({bottom_h}px) by default"
        )
        # And the chart still has enough room for actual candles.
        assert chart_h >= 300, f"chart-view got only {chart_h}px — would be unusable"
    finally:
        win.close()


def test_user_can_drag_bottom_tabs_past_the_old_cap(qapp: QApplication) -> None:
    """Pulling the bottom panel up past the old 400 px cap must
    succeed. Before the resize fix, `bottom_tabs.setMaximumHeight(400)`
    snapped it back to 400 — the user could never reveal the full
    Strategy-Tester form (Symbol/TF/Start/End/Strategy + Parameters +
    Run). We simulate the splitter drag and assert the bottom panel
    settles well above 400 px."""
    _wipe_main_window_settings()
    win = MainWindow()
    win.resize(1400, 900)
    win.show()
    qapp.processEvents()
    try:
        total = sum(win._outer_splitter.sizes())  # type: ignore[attr-defined]
        # Aim for ~60 % bottom. Qt may clamp to widget sizeHints, but
        # the result must clear the old 400 px cap.
        target_chart = int(total * 0.4)
        target_bottom = total - target_chart
        win._outer_splitter.setSizes([target_chart, target_bottom])  # type: ignore[attr-defined]
        qapp.processEvents()
        sizes = win._outer_splitter.sizes()  # type: ignore[attr-defined]
        assert sizes[1] > 400, (
            f"bottom-tabs got only {sizes[1]}px after a drag past the old "
            f"400 px cap — user-resize is still being blocked"
        )
    finally:
        win.close()


def test_bottom_tabs_is_freely_resizable(qapp: QApplication) -> None:
    """Regression for the post-lightweight-charts layout bug: bottom-
    tabs no longer carries a maximumHeight cap. Without this, the
    user couldn't drag the splitter up to see the full Strategy-Tester
    form (Symbol/TF/Start/End/Strategy + Parameters + Run)."""
    win = MainWindow()
    # No cap = Qt's QWIDGETSIZE_MAX (16_777_215). Any value far above
    # the cap we used to set (400) proves the constraint was removed.
    assert win.bottom_tabs.maximumHeight() > 10_000
    win.close()


def _wipe_main_window_settings() -> None:
    """Clean QSettings to insulate a test from prior-session state."""
    from PySide6.QtCore import QSettings  # noqa: PLC0415

    s = QSettings("TickForge", "TickForge")
    for key in (
        "ui2/geometry",
        "ui2/state",
        "ui2/splitter",
        "ui2/sidebar_splitter",
        "ui2/outer_splitter",
        "ui2/bottomTabsCollapsed",
        "ui2/sideToolbarCollapsed",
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
        # Hidden by default: the rail only holds placeholders.
        assert not win.side_toolbar.isVisible()
        win.top_bar.side_toolbar_toggle.toggle()
        qapp.processEvents()
        assert win.side_toolbar.isVisible()
        win.top_bar.side_toolbar_toggle.toggle()
        qapp.processEvents()
        assert not win.side_toolbar.isVisible()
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
        # Collapse the bottom panel, open the icon rail, save, close.
        win.top_bar.bottom_tabs_toggle.toggle()
        win.top_bar.side_toolbar_toggle.toggle()
        qapp.processEvents()
        win._save_geometry()  # type: ignore[attr-defined]
        win.close()

        # Re-open: both choices should be restored.
        win2 = MainWindow()
        win2.show()
        qapp.processEvents()
        try:
            assert not win2.bottom_tabs.isVisible()
            assert win2.side_toolbar.isVisible()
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

    s = QSettings("TickForge", "TickForge")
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
    s.setValue("ui2/outer_splitter", blob_splitter.saveState())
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
        s.remove("ui2/outer_splitter")
        s.sync()
