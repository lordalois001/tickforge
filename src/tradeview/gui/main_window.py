"""TradeView main window.

Composes the Phase-4 GUI scaffold:

* **Toolbar**: SymbolSelector, TimeframeSwitch, StrategyPicker, a
  ParameterEditor placeholder (filled when a strategy is selected),
  and a Refresh button.
* **Centre**: a vertical QSplitter holding the ChartPane on top and an
  optional VolumePane underneath. The volume pane's X-axis mirrors
  the chart pane's via ViewBox-link.
* **Status bar**: DB-connection-status label, current data-range, and
  the chart's repaint FPS.
* **Menu**: File (Quit), View (toggle volume pane, toggle fullscreen),
  Help (About).
* **Persistence**: window geometry + state + splitter sizes via
  QSettings("TradeView", "TradeView"); restored on construction,
  saved in closeEvent.

Async I/O uses `qasync.asyncSlot` so we can `await` `BarRepository`
calls inside Qt signal handlers without freezing the UI. The
TradeViewMainWindow class itself stays simple: a `_reload()` coroutine
that the toolbar signals trigger via `_schedule_reload()`.

Phase-4 default time range: latest 90 days of bars the selected
symbol has in storage (anchored to `latest_bar()`). The range is
shown verbatim in the status bar; a proper date picker is a later
phase.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl
import qasync
from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import Timeframe
from tradeview.discovery.registry import Registry
from tradeview.gui.panes.chart_pane import ChartPane
from tradeview.gui.panes.volume_pane import VolumePane
from tradeview.gui.theme import colors, fonts
from tradeview.gui.widgets.bottom_tabs import BottomTabs
from tradeview.gui.widgets.parameter_editor import ParameterEditor
from tradeview.gui.widgets.side_toolbar import SideToolbar
from tradeview.gui.widgets.top_bar import TopBar
from tradeview.logging import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from tradeview.strategy.base import Strategy

__all__ = ["MainWindow"]

_log = get_logger(__name__)

# How many days back from the latest stored bar we load by default.
DEFAULT_LOOKBACK_DAYS = 90


class MainWindow(QMainWindow):
    """The Phase-4 main window."""

    def __init__(  # noqa: PLR0915 — composed widget tree, intentionally inlined
        self,
        *,
        strategies_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("TradeView")
        self.resize(QSize(1400, 900))

        self._strategies_dir = strategies_dir
        self._discovered_strategies: dict[str, type[Strategy]] = {}
        self._current_symbol: str | None = None
        self._current_timeframe: Timeframe = Timeframe.M5

        # ─── top bar + side toolbar ──────────────────────────────────
        self.top_bar = TopBar()
        self.side_toolbar = SideToolbar(self)
        # The side rail is pinned via `addToolBar(LeftToolBarArea, …)`
        # so QMainWindow handles its placement; the top bar lives in
        # the central layout so it sits *after* the side rail
        # horizontally (TradingView ordering).
        self.addToolBar(Qt.ToolBarArea.LeftToolBarArea, self.side_toolbar)
        self.side_toolbar.entryActivated.connect(self.side_toolbar.stub_handler(self))
        self.side_toolbar.settingsRequested.connect(self._show_settings_menu)

        # Backwards-compat handles for tests / screenshots that touched
        # the old attribute names.
        self.symbol_selector = self.top_bar.symbol_selector
        self.timeframe_switch = self.top_bar.timeframe_switch
        self.strategy_picker = self.top_bar.strategy_picker
        self.refresh_button = self.top_bar.refresh_button

        # ─── central layout ──────────────────────────────────────────
        central = QWidget(self)
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.top_bar)

        self.chart_pane = ChartPane()
        self.volume_pane = VolumePane(link_view=self.chart_pane.view_box)
        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.addWidget(self.chart_pane)
        self._splitter.addWidget(self.volume_pane)
        # Volume sits at ~25% of the chart-stack height (was ~50% in
        # Phase 4 where stretch-factors fought against the default
        # equalisation). Concrete sizes are deterministic across show
        # sequences; the user can drag the handle freely afterwards.
        self._splitter.setSizes([800, 200])
        self._splitter.setStretchFactor(0, 4)
        self._splitter.setStretchFactor(1, 1)

        # Sidebar for parameter editor — appears once a strategy is
        # selected. Lives in a QGroupBox so it has a labelled border.
        self._params_box = QGroupBox("Parameters")
        self._params_layout = QFormLayout(self._params_box)
        self._params_editor: ParameterEditor | None = None
        self._params_box.setMinimumWidth(280)

        sidebar_splitter = QSplitter(Qt.Orientation.Horizontal)
        sidebar_splitter.addWidget(self._splitter)
        sidebar_splitter.addWidget(self._params_box)
        sidebar_splitter.setStretchFactor(0, 5)
        sidebar_splitter.setStretchFactor(1, 1)

        # Bottom tabs sit under the chart-stack via an outer vertical
        # splitter. ~80/20 default; user can drag the handle.
        self.bottom_tabs = BottomTabs()
        outer_splitter = QSplitter(Qt.Orientation.Vertical)
        outer_splitter.addWidget(sidebar_splitter)
        outer_splitter.addWidget(self.bottom_tabs)
        outer_splitter.setSizes([800, 200])
        outer_splitter.setStretchFactor(0, 4)
        outer_splitter.setStretchFactor(1, 1)
        central_layout.addWidget(outer_splitter)
        self.setCentralWidget(central)
        self._sidebar_splitter = sidebar_splitter
        self._outer_splitter = outer_splitter

        # ─── status bar ──────────────────────────────────────────────
        status = QStatusBar(self)
        # Bigger, more legible mono font for the bar — moved up from
        # mono_sm to mono so DB / range labels are readable at
        # standard zoom levels. Padding bumps so the bar doesn't feel
        # cramped against the splitter handle above it.
        status.setStyleSheet(
            f"color: {colors.text_secondary}; "
            f"font-family: '{fonts.mono.family}'; "
            f"font-size: {fonts.mono.size_px}px; "
            f"padding: 4px 8px;"
        )
        self._db_label = QLabel("DB: unknown")
        self._db_label.setMinimumWidth(160)
        self._range_label = QLabel("Range: —")
        self._fps_label = QLabel("")  # filled in if/when we wire perf metrics
        status.addPermanentWidget(self._db_label)
        # Visual separator between status-bar sections.
        sep1 = QLabel("│")
        sep1.setStyleSheet(f"color: {colors.border_default}; padding: 0 6px;")
        status.addPermanentWidget(sep1)
        status.addPermanentWidget(self._range_label, 1)
        status.addPermanentWidget(self._fps_label)
        self.setStatusBar(status)

        # ─── menu hidden — actions live in the Settings popup ────────
        self.menuBar().hide()

        # ─── wiring ──────────────────────────────────────────────────
        self.top_bar.symbolChanged.connect(self._on_symbol_changed)
        self.top_bar.timeframeChanged.connect(self._on_timeframe_changed)
        self.top_bar.strategyChanged.connect(self._on_strategy_changed)
        self.top_bar.refreshClicked.connect(self._schedule_reload)
        # Two icon stubs route to QMessageBox by default. MainWindow
        # owns the routing so the upcoming Phase-5 panels can hijack
        # these without touching TopBar.
        self.top_bar.indicatorsClicked.connect(self._stub_indicators)
        self.top_bar.testerClicked.connect(self._stub_tester)

        # ─── restore persisted geometry / state ──────────────────────
        self._restore_geometry()

        # ─── initial population (deferred to first event-loop tick) ──
        self._scheduled_initial_load = False

    # ─── lifecycle hooks ─────────────────────────────────────────────

    def start(self) -> None:
        """Kick off the first async population (symbols + strategies).

        Called once by the host (`tradeview gui` CLI). We don't run it
        in the constructor because qasync needs the event loop to be
        active before scheduling tasks.
        """
        if self._scheduled_initial_load:
            return
        self._scheduled_initial_load = True
        self._populate_strategies()
        self._populate_symbols()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 — Qt API
        self._save_geometry()
        super().closeEvent(event)

    # ─── async slots ─────────────────────────────────────────────────

    @qasync.asyncSlot()  # type: ignore[untyped-decorator]
    async def _populate_symbols(self) -> None:
        try:
            async with BarRepository.from_settings() as repo:
                symbols = await repo.list_symbols()
        except Exception as exc:  # pragma: no cover — wire-up error path
            _log.exception("gui.symbols.fetch_failed")
            self._db_label.setText("DB: error")
            QMessageBox.warning(
                self,
                "Could not load symbols",
                f"Failed to query the database:\n\n{exc}",
            )
            self.symbol_selector.set_symbols([])
            return
        self._db_label.setText(f"DB: ok ({len(symbols)} symbols)")
        self.symbol_selector.set_symbols(symbols)
        # set_symbols already emits symbolChanged for the first entry,
        # which schedules the bar reload via _on_symbol_changed.

    @qasync.asyncSlot()  # type: ignore[untyped-decorator]
    async def _reload(self) -> None:
        symbol = self._current_symbol
        tf = self._current_timeframe
        if symbol is None:
            self.chart_pane.set_empty_state("Pick a symbol from the toolbar to load chart data.")
            self.volume_pane.set_data(pl.DataFrame())
            return
        try:
            async with BarRepository.from_settings() as repo:
                latest = await repo.latest_bar(symbol, tf)
                if latest is None:
                    self._show_no_data(symbol, tf)
                    return
                end = latest.time + timedelta(seconds=tf.seconds)
                start = end - timedelta(days=DEFAULT_LOOKBACK_DAYS)
                df = await repo.get_bars(symbol, tf, start, end)
        except Exception as exc:  # pragma: no cover — wire-up error path
            _log.exception("gui.bars.fetch_failed")
            QMessageBox.warning(
                self,
                "Could not load bars",
                f"Failed to query {symbol} {tf.value}:\n\n{exc}",
            )
            return
        if df.height == 0:
            self._show_no_data(symbol, tf)
            return
        self.chart_pane.set_data(df)
        self.volume_pane.set_data(df)
        self._range_label.setText(
            f"Range: {df['time'].min()!s}  →  {df['time'].max()!s}   ({df.height:,} bars)"
        )

    # ─── slot routers ────────────────────────────────────────────────

    def _on_symbol_changed(self, symbol: str) -> None:
        self._current_symbol = symbol
        self._schedule_reload()

    def _on_timeframe_changed(self, tf: Timeframe) -> None:
        self._current_timeframe = tf
        self._schedule_reload()

    def _on_strategy_changed(self, name: str) -> None:
        cls = self._discovered_strategies.get(name)
        if cls is None:
            return
        # Tear down any prior editor.
        if self._params_editor is not None:
            self._params_editor.deleteLater()
            self._params_editor = None
        # Reset the layout — recreate. (deleteLater alone doesn't drop
        # the layout entry until the event loop returns.)
        while self._params_layout.rowCount():
            self._params_layout.removeRow(0)
        editor = ParameterEditor(cls)
        self._params_editor = editor
        self._params_layout.addRow(editor)

    def _schedule_reload(self, *_unused: object) -> None:
        # qasync.asyncSlot is called as a regular method here; it
        # schedules the coroutine on the running event loop. We ignore
        # any args coming from the connected signal (e.g. the bool from
        # `QPushButton.clicked`).
        self._reload()

    # ─── helpers ─────────────────────────────────────────────────────

    def _populate_strategies(self) -> None:
        if self._strategies_dir is None:
            return
        reg = Registry()
        result = reg.scan(strategies_dir=self._strategies_dir)
        self._discovered_strategies = dict(result.strategies)
        self.strategy_picker.set_discovery_result(result, source_dir=str(self._strategies_dir))

    def _show_no_data(self, symbol: str, tf: Timeframe) -> None:
        msg = (
            f"No bars in storage for {symbol} on the {tf.value} timeframe.\n\n"
            f"Run:\n"
            f"    tradeview ingest dukascopy --symbol {symbol} \\\n"
            f"        --path <DATA_DIR> --since YYYY-MM-DD --until YYYY-MM-DD"
        )
        self.chart_pane.set_empty_state(msg)
        self.volume_pane.set_data(pl.DataFrame())
        self._range_label.setText(f"Range: —  (no bars for {symbol} {tf.value})")

    def _show_settings_menu(self) -> None:
        """Popup menu anchored to the Settings cog in the side rail.

        Hosts the few actions that used to live in the native menubar:
        toggle the volume pane, toggle fullscreen, show About, quit.
        Routed through the same callbacks as before so the behaviour
        is unchanged — only the discovery path moves.
        """
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415 — local for laziness

        menu = QMenu(self)
        toggle_volume = QAction("Show Volume Pane", self, checkable=True)
        toggle_volume.setChecked(self.volume_pane.isVisible())
        toggle_volume.toggled.connect(self.volume_pane.setVisible)
        menu.addAction(toggle_volume)
        toggle_tabs = QAction("Show Bottom Panel", self, checkable=True)
        toggle_tabs.setChecked(self.bottom_tabs.isVisible())
        toggle_tabs.toggled.connect(self.bottom_tabs.setVisible)
        menu.addAction(toggle_tabs)
        toggle_fs = QAction("Fullscreen", self, checkable=True)
        toggle_fs.setChecked(self.isFullScreen())
        toggle_fs.toggled.connect(self._toggle_fullscreen)
        menu.addAction(toggle_fs)
        menu.addSeparator()
        about = QAction("About TradeView", self)
        about.triggered.connect(self._show_about)
        menu.addAction(about)
        menu.addSeparator()
        quit_action = QAction("Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        menu.addAction(quit_action)
        # Anchor the popup to the bottom-left of the Settings button.
        settings_btn = self.side_toolbar.settings_button
        pos = settings_btn.mapToGlobal(settings_btn.rect().topRight())
        menu.exec(pos)

    def _toggle_fullscreen(self, checked: bool) -> None:
        if checked:
            self.showFullScreen()
        else:
            self.showNormal()

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About TradeView",
            "<h2>TradeView</h2>"
            "<p>Python TradingView clone — Phase 4 GUI scaffold.</p>"
            "<p>Theme: dark with accent-blue highlights.</p>",
        )

    def _stub_indicators(self) -> None:
        QMessageBox.information(
            self,
            "Indicators",
            "The indicator editor is coming in Phase 5.\n\n"
            "For now, ctx.indicator() works inside strategies — "
            "see strategies/_test_sma_crossover.py.",
        )

    def _stub_tester(self) -> None:
        QMessageBox.information(
            self,
            "Strategy Tester",
            "The strategy tester is coming in Phase 5.\n\n"
            "For now, run a backtest from Python via "
            "tradeview.backtest.engine.BacktestEngine.",
        )

    # ─── QSettings ──────────────────────────────────────────────────

    def _settings(self) -> QSettings:
        return QSettings("TradeView", "TradeView")

    def _restore_geometry(self) -> None:
        s = self._settings()
        geom = s.value("MainWindow/geometry")
        if geom is not None:
            self.restoreGeometry(geom)
        state = s.value("MainWindow/state")
        if state is not None:
            self.restoreState(state)
        splitter_state = s.value("MainWindow/splitter")
        if splitter_state is not None:
            self._splitter.restoreState(splitter_state)
        sidebar_state = s.value("MainWindow/sidebar_splitter")
        if sidebar_state is not None:
            self._sidebar_splitter.restoreState(sidebar_state)
        outer_state = s.value("MainWindow/outer_splitter")
        if outer_state is not None:
            self._outer_splitter.restoreState(outer_state)

    def _save_geometry(self) -> None:
        s = self._settings()
        s.setValue("MainWindow/geometry", self.saveGeometry())
        s.setValue("MainWindow/state", self.saveState())
        s.setValue("MainWindow/splitter", self._splitter.saveState())
        s.setValue("MainWindow/sidebar_splitter", self._sidebar_splitter.saveState())
        s.setValue("MainWindow/outer_splitter", self._outer_splitter.saveState())
