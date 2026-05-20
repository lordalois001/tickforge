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
    QPushButton,
    QSplitter,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import Timeframe
from tradeview.discovery.registry import Registry
from tradeview.gui.panes.chart_pane import ChartPane
from tradeview.gui.panes.volume_pane import VolumePane
from tradeview.gui.theme import colors, fonts
from tradeview.gui.widgets.parameter_editor import ParameterEditor
from tradeview.gui.widgets.strategy_picker import StrategyPicker
from tradeview.gui.widgets.symbol_selector import SymbolSelector
from tradeview.gui.widgets.timeframe_switch import TimeframeSwitch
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

        # ─── toolbar ─────────────────────────────────────────────────
        toolbar = QToolBar("Main", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        self.symbol_selector = SymbolSelector()
        self.timeframe_switch = TimeframeSwitch()
        self.strategy_picker = StrategyPicker()
        self.refresh_button = QPushButton("Refresh")
        toolbar.addWidget(QLabel("Symbol: "))
        toolbar.addWidget(self.symbol_selector)
        toolbar.addSeparator()
        toolbar.addWidget(self.timeframe_switch)
        toolbar.addSeparator()
        toolbar.addWidget(QLabel("Strategy: "))
        toolbar.addWidget(self.strategy_picker)
        toolbar.addSeparator()
        toolbar.addWidget(self.refresh_button)

        # ─── central layout ──────────────────────────────────────────
        central = QWidget(self)
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        self.chart_pane = ChartPane()
        self.volume_pane = VolumePane(link_view=self.chart_pane.view_box)
        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.addWidget(self.chart_pane)
        self._splitter.addWidget(self.volume_pane)
        # Chart gets the lion's share (4:1).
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
        central_layout.addWidget(sidebar_splitter)
        self.setCentralWidget(central)
        self._sidebar_splitter = sidebar_splitter

        # ─── status bar ──────────────────────────────────────────────
        status = QStatusBar(self)
        status.setStyleSheet(
            f"color: {colors.text_secondary}; "
            f"font-family: '{fonts.mono_sm.family}'; "
            f"font-size: {fonts.mono_sm.size_px}px;"
        )
        self._db_label = QLabel("DB: unknown")
        self._range_label = QLabel("Range: —")
        self._fps_label = QLabel("")  # filled in if/when we wire perf metrics
        status.addPermanentWidget(self._db_label)
        status.addPermanentWidget(self._range_label, 1)
        status.addPermanentWidget(self._fps_label)
        self.setStatusBar(status)

        # ─── menu ────────────────────────────────────────────────────
        self._build_menu()

        # ─── wiring ──────────────────────────────────────────────────
        self.symbol_selector.symbolChanged.connect(self._on_symbol_changed)
        self.timeframe_switch.timeframeChanged.connect(self._on_timeframe_changed)
        self.strategy_picker.strategyChanged.connect(self._on_strategy_changed)
        self.refresh_button.clicked.connect(self._schedule_reload)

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

    def _build_menu(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        view_menu = bar.addMenu("&View")
        toggle_volume = QAction("Show &Volume", self, checkable=True)
        toggle_volume.setChecked(True)
        toggle_volume.toggled.connect(self.volume_pane.setVisible)
        view_menu.addAction(toggle_volume)
        toggle_fs = QAction("&Fullscreen", self, checkable=True)
        toggle_fs.setShortcut("F11")
        toggle_fs.toggled.connect(self._toggle_fullscreen)
        view_menu.addAction(toggle_fs)

        help_menu = bar.addMenu("&Help")
        about_action = QAction("&About TradeView", self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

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

    def _save_geometry(self) -> None:
        s = self._settings()
        s.setValue("MainWindow/geometry", self.saveGeometry())
        s.setValue("MainWindow/state", self.saveState())
        s.setValue("MainWindow/splitter", self._splitter.saveState())
        s.setValue("MainWindow/sidebar_splitter", self._sidebar_splitter.saveState())
