"""TickForge main window.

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
  QSettings("TickForge", "TickForge"); restored on construction,
  saved in closeEvent.

Async I/O uses `qasync.asyncSlot` so we can `await` `BarRepository`
calls inside Qt signal handlers without freezing the UI. The
TickForgeMainWindow class itself stays simple: a `_reload()` coroutine
that the toolbar signals trigger via `_schedule_reload()`.

Phase-4 default time range: latest 90 days of bars the selected
symbol has in storage (anchored to `latest_bar()`). The range is
shown verbatim in the status bar; a proper date picker is a later
phase.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import polars as pl
import qasync
from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QGroupBox,
    QLabel,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from tickforge.backtest.commission import PerContract
from tickforge.backtest.engine import BacktestResult
from tickforge.backtest.event_log import EventLog, EventType
from tickforge.backtest.slippage import FixedTickSlippage
from tickforge.backtest.types import Trade
from tickforge.config import get_settings
from tickforge.data.aggregation.bar_builder import BarBuilder
from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.storage._pool import create_pool
from tickforge.data.storage.optimizer_repository import OptimizerRepository
from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import Bar, Timeframe
from tickforge.discovery.registry import Registry
from tickforge.gui.chart_view import ChartView
from tickforge.gui.panes.equity_curve_pane import EquityCurvePane
from tickforge.gui.panes.oscillator_pane import OscillatorPane
from tickforge.gui.replay.controller import ReplayController, ReplaySpeed
from tickforge.gui.replay.indicator_series import compute_indicator_series
from tickforge.gui.replay.runner import BacktestRunner, RunConfig
from tickforge.gui.replay.trade_replay_controller import (
    TradeReplayConfig,
    TradeReplayController,
)
from tickforge.gui.theme import colors, fonts
from tickforge.gui.widgets.bottom_tabs import BottomTabs
from tickforge.gui.widgets.cache_hit_replay_dialog import (
    CacheHitChoice,
    CacheHitReplayDialog,
)
from tickforge.gui.widgets.metrics_view import MetricsView
from tickforge.gui.widgets.optimizer_tab import (
    OptimizerMethod,
    OptimizerRunRequest,
    OptimizerTab,
    OptimizerTabState,
)
from tickforge.gui.widgets.order_book import OrderBookStub
from tickforge.gui.widgets.replay_controls import ReplayControls
from tickforge.gui.widgets.side_toolbar import SideToolbar
from tickforge.gui.widgets.strategy_tester_tab import (
    RunRequest,
    RunState,
    StrategyTesterTab,
)
from tickforge.gui.widgets.top_bar import TopBar
from tickforge.gui.widgets.trade_list import TradeListView
from tickforge.logging import get_logger
from tickforge.optimization.objective import build_objective
from tickforge.optimization.optimizer import (
    BayesianOptimizer,
    GridSearchOptimizer,
    Optimizer,
    RandomSearchOptimizer,
)
from tickforge.optimization.pool_runner import PoolOptimizerRunner
from tickforge.optimization.runner import OptimizerRunner, RunSpec
from tickforge.optimization.search_space import SearchSpace
from tickforge.optimization.trial import Trial

if TYPE_CHECKING:
    from pathlib import Path

    from tickforge.strategy.base import Strategy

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
        self.setWindowTitle("TickForge")
        self.resize(QSize(1400, 900))

        self._strategies_dir = strategies_dir
        self._discovered_strategies: dict[str, type[Strategy]] = {}
        self._current_symbol: str | None = None
        self._range_symbol: str | None = None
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
        # Strategy lives in the Backtest panel; the other two are placeholders.
        for unused in (
            self.top_bar.strategy_picker,
            self.top_bar.indicators_button,
            self.top_bar.tester_button,
        ):
            unused.setVisible(False)

        # ─── central layout ──────────────────────────────────────────
        central = QWidget(self)
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.top_bar)

        # Chart view: lightweight-charts inside a QWebEngineView. Volume
        # renders as a sub-pane *inside* the chart (lightweight-charts'
        # built-in histogram-series-with-scale-margins pattern) so we
        # no longer mount a separate VolumePane in the splitter.
        #
        # The bar_fetcher closure hands lazy-load requests off to a fresh
        # BarRepository connection. JS calls `bridge.request_more_left`,
        # the bridge schedules the async fetch through this callable, and
        # responds with `push_append_left` when the bars arrive.
        self.chart_view = ChartView(bar_fetcher=self._fetch_bars_for_chart)
        self.equity_pane = EquityCurvePane(link_view=None)
        self.oscillator_pane = OscillatorPane(link_view=None)
        # Replay-mode sub-panes start hidden — they only appear after
        # the user finishes a backtest run from the Strategy-Tester tab.
        self.equity_pane.setVisible(False)
        self.oscillator_pane.setVisible(False)
        # Replay controls strip sits directly under the chart stack.
        # Hidden until a backtest run completes; mirrors the same
        # progressive-disclosure pattern as the panes above.
        self.replay_controller = ReplayController(self)
        self.replay_controls = ReplayControls(self.replay_controller, self)
        self.replay_controls.setVisible(False)
        # Trade markers are now pushed through the ChartView bridge —
        # `chart_view.set_trade_markers(trades)` — so there is no
        # separate overlay object to construct.
        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.addWidget(self.chart_view)
        self._splitter.addWidget(self.equity_pane)
        self._splitter.addWidget(self.oscillator_pane)
        # Chart dominates; equity + oscillator are accent panes that
        # only appear after a backtest run. Lightweight-charts handles
        # its own time-axis cursor + volume sub-pane, so the explicit
        # X-link the old VolumePane needed is gone.
        self._splitter.setSizes([700, 200, 100])
        self._splitter.setStretchFactor(0, 7)
        self._splitter.setStretchFactor(1, 2)
        self._splitter.setStretchFactor(2, 1)

        # Sidebar for parameter editor — appears once a strategy is
        # selected. Lives in a QGroupBox (for the labelled border)
        # whose body is a QScrollArea: a strategy with many params
        # (e.g. AsiaFakeout has 13) would otherwise force the form's
        # minimumSizeHint into the sidebar splitter, clamping the
        # whole sidebar to the editor's natural width / height. The
        # scroll area absorbs that hint so the splitter stays free.
        self._params_box = QGroupBox("Backtest")
        self._params_box.setMinimumWidth(280)
        _params_outer = QVBoxLayout(self._params_box)
        _params_outer.setContentsMargins(0, 0, 0, 0)
        _params_outer.setSpacing(0)
        _params_scroll = QScrollArea(self._params_box)
        _params_scroll.setWidgetResizable(True)
        _params_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        _params_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        _params_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.strategy_tester_tab = StrategyTesterTab()
        _params_scroll.setWidget(self.strategy_tester_tab)
        _params_outer.addWidget(_params_scroll)

        sidebar_splitter = QSplitter(Qt.Orientation.Horizontal)
        sidebar_splitter.addWidget(self._splitter)
        sidebar_splitter.addWidget(self._params_box)
        sidebar_splitter.setStretchFactor(0, 5)
        sidebar_splitter.setStretchFactor(1, 1)
        sidebar_splitter.setSizes([1080, 320])

        # Bottom tabs sit under the chart-stack via an outer vertical
        # splitter. 70/30 default — gives the chart the room it needs
        # for candle visibility while still leaving the bottom-tab
        # area usable. No max-height cap: the user must be able to
        # drag the splitter freely (TradingView-style) when editing
        # long strategy-parameter forms in the Strategy-Tester tab.
        # The default sizes + stretch factors below keep the 70/30
        # ratio honest at startup despite OptimizerTab's large
        # sizeHint.
        self.bottom_tabs = BottomTabs()
        chart_and_controls = QWidget(self)
        cc_layout = QVBoxLayout(chart_and_controls)
        cc_layout.setContentsMargins(0, 0, 0, 0)
        cc_layout.setSpacing(0)
        cc_layout.addWidget(sidebar_splitter, 1)
        cc_layout.addWidget(self.replay_controls)

        outer_splitter = QSplitter(Qt.Orientation.Vertical)
        outer_splitter.addWidget(chart_and_controls)
        outer_splitter.addWidget(self.bottom_tabs)
        outer_splitter.setSizes([700, 300])
        outer_splitter.setStretchFactor(0, 7)
        outer_splitter.setStretchFactor(1, 3)
        central_layout.addWidget(outer_splitter)
        self.setCentralWidget(central)
        self._sidebar_splitter = sidebar_splitter
        self._outer_splitter = outer_splitter

        # ─── Strategy Tester tab + Output tab content ────────────────
        self.optimizer_tab = OptimizerTab()
        self.metrics_view = MetricsView()
        self.trade_list_view = TradeListView()
        self.order_book_stub = OrderBookStub()
        self._mount_phase5_tabs()

        # ─── optimizer state ─────────────────────────────────────────
        self._optimizer_task: asyncio.Task[Any] | None = None
        self._optimizer_dashboard_proc: Any | None = None  # QProcess at runtime
        self._optimizer_study_path: Path | None = None

        # ─── runner state ────────────────────────────────────────────
        self._runner: BacktestRunner | None = None
        # Primary-tf bars handed to ReplayController + sub-panes; kept
        # around so the replay can resolve `current_idx -> bar`.
        self._replay_bars: list[Bar] = []

        # ─── Trade-Replay-Mode (Phase 5c Part 2) ─────────────────────
        self._trade_replay_controller: TradeReplayController | None = None
        # Latest clicked trade — tests + the trade-replay handler use
        # this; set by `_on_trade_replay_requested`.
        self._last_trade_replay_request: Trade | None = None
        # SL/TP histories extracted from the event log when a replay is
        # entered — exposed to external consumers (tooltip widgets).
        self._trade_replay_sl_history: list[tuple[datetime, float]] = []
        self._trade_replay_tp_history: list[tuple[datetime, float]] = []
        # Holder for the in-flight S1-bar fetch task (kept reachable so
        # the garbage collector doesn't cancel a pending fetch).
        self._trade_replay_fetch_task: asyncio.Task[None] | None = None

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
        # Indicators stub stays a QMessageBox for now (Phase 8); the
        # tester icon jumps straight to the Strategy-Tester tab now
        # that it has real content.
        self.top_bar.indicatorsClicked.connect(self._stub_indicators)
        self.top_bar.testerClicked.connect(self._focus_strategy_tester)
        # Panel-collapse toggles (post-Phase-5c BUG C). Default: both
        # panels expanded; toggling persists in QSettings (restored in
        # `_restore_geometry`). Keyboard shortcuts registered below.
        self.top_bar.sideToolbarToggled.connect(self._on_side_toolbar_toggled)
        self.top_bar.bottomTabsToggled.connect(self._on_bottom_tabs_toggled)
        # Last-known expanded sizes of the outer splitter; restored on
        # un-collapse so the user gets their previous ratio back.
        self._outer_sizes_when_expanded: list[int] = [700, 300]
        # Persisted collapse flags (restored in _restore_geometry).
        self._bottom_tabs_collapsed: bool = False
        self._side_toolbar_collapsed: bool = False

        # Keyboard shortcuts (Ctrl+B / Ctrl+Alt+B).
        toggle_bottom_action = QAction("Toggle Bottom Panel", self)
        toggle_bottom_action.setShortcut(QKeySequence("Ctrl+B"))
        toggle_bottom_action.triggered.connect(self.top_bar.bottom_tabs_toggle.toggle)
        self.addAction(toggle_bottom_action)
        toggle_side_action = QAction("Toggle Side Panel", self)
        toggle_side_action.setShortcut(QKeySequence("Ctrl+Alt+B"))
        toggle_side_action.triggered.connect(self.top_bar.side_toolbar_toggle.toggle)
        self.addAction(toggle_side_action)

        # Replay wiring: ReplayController → all dependent widgets.
        self.replay_controller.tickChanged.connect(self._on_replay_tick)
        self.bottom_tabs.tabChanged.connect(self._on_bottom_tab_changed)
        self.strategy_tester_tab.runRequested.connect(self._on_run_requested)

        # Optimizer-tab wiring. Three signals: run / stop / replay.
        self.optimizer_tab.optimizerRunRequested.connect(self._on_optimizer_run_requested)
        self.optimizer_tab.optimizerStopRequested.connect(self._on_optimizer_stop_requested)
        self.optimizer_tab.replayRequested.connect(self._on_optimizer_replay_requested)
        self.optimizer_tab.set_dashboard_handler(self._on_optimizer_dashboard_clicked)

        # Trade-Replay wiring (Phase 5c Part 2).
        self.trade_list_view.tradeReplayRequested.connect(self._on_trade_replay_requested)
        self.replay_controls.exitTradeReplayRequested.connect(self._on_exit_trade_replay_requested)

        # ─── restore persisted geometry / state ──────────────────────
        self._restore_geometry()

        # ─── initial population (deferred to first event-loop tick) ──
        self._scheduled_initial_load = False

    # ─── lifecycle hooks ─────────────────────────────────────────────

    def start(self) -> None:
        """Kick off the first async population (symbols + strategies).

        Called once by the host (`tickforge gui` CLI). We don't run it
        in the constructor because qasync needs the event loop to be
        active before scheduling tasks.
        """
        if self._scheduled_initial_load:
            return
        self._scheduled_initial_load = True
        self._populate_strategies()
        self._populate_symbols()

    def showEvent(self, event: object) -> None:  # noqa: N802 — Qt API
        """Anchor the outer-splitter ratio on first show.

        Two cases land here on first paint:

        * Clean QSettings → restore the intended 70/30 default. The
          constructor's `setSizes([700, 300])` gets overridden during
          Qt's initial layout pass because the splitter biases toward
          children's sizeHints; we re-assert post-show when the splitter
          has a real total to allocate.
        * Saved state where a prior session left the chart-stack
          crushed to < 100 px → defensive override back to 70/30. This
          was applied inside `_restore_geometry` before, but pre-show
          the splitter has no real geometry so the override got
          clamped to child minimums and produced a useless result.

        Both paths only run on the first show so subsequent
        `setVisible(True)` calls (e.g. from un-collapsing the bottom
        panel) don't fight the user's drag.
        """
        super().showEvent(event)  # type: ignore[arg-type]
        if not getattr(self, "_initial_splitter_applied", False):
            self._initial_splitter_applied = True
            # Defer one event-loop tick so the splitter has finished
            # its post-show layout pass before we read the sizes.
            from PySide6.QtCore import QTimer  # noqa: PLC0415

            QTimer.singleShot(0, self._anchor_initial_splitter_sizes)

    def _anchor_initial_splitter_sizes(self) -> None:
        """Apply the 70/30 outer-splitter default on first show, or
        recover from a saved state where the chart-stack got crushed.

        Clean QSettings → restore the intended 70/30 ratio (the
        constructor's `setSizes([700, 300])` gets overridden during
        Qt's initial layout pass because the splitter biases toward
        sizeHints).

        Saved state with chart-stack < 30 % of total → defensive
        recovery, same ratio. We check the ratio rather than an
        absolute pixel floor because Qt clamps chart-stack to
        `chart_view.minimumHeight()` (120 px) before we ever see it,
        so an absolute `< 100` check would never fire.
        """
        sizes = self._outer_splitter.sizes()
        if len(sizes) < 2:
            return
        total = sum(sizes) or 1000
        has_saved = self._settings().value("ui2/outer_splitter") is not None
        chart_ratio = sizes[0] / total if total else 0.0
        needs_default = not has_saved
        needs_recovery = has_saved and chart_ratio < 0.3
        if needs_default or needs_recovery:
            self._outer_splitter.setSizes([int(total * 0.7), int(total * 0.3)])

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 — Qt API
        # Don't persist the taller optimizer split as the normal layout.
        self._show_bottom_tab("Results")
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
        # The panels need the list before the selector announces a symbol.
        self.strategy_tester_tab.set_symbols(symbols)
        self.optimizer_tab.set_symbols(symbols)
        self.symbol_selector.set_symbols(symbols)
        preferred = str(self._settings().value("ui2/symbol", "NQ_100"))
        if preferred in symbols:
            self.symbol_selector.setCurrentText(preferred)
        # set_symbols already emits symbolChanged for the first entry,
        # which schedules the bar reload via _on_symbol_changed.

    @qasync.asyncSlot()  # type: ignore[untyped-decorator]
    async def _reload(self) -> None:
        symbol = self._current_symbol
        tf = self._current_timeframe
        if symbol is None:
            self.chart_view.set_empty_state("Pick a symbol from the toolbar to load chart data.")
            return
        try:
            async with BarRepository.from_settings() as repo:
                latest = await repo.latest_bar(symbol, tf)
                stored = await repo.data_range(symbol)
                first, last = stored if stored is not None else (None, None)
                # A newer selection may have arrived while we were waiting.
                if symbol != self._current_symbol:
                    return
                if symbol != self._range_symbol:
                    self._range_symbol = symbol
                    self.strategy_tester_tab.set_data_range(first, last)
                    self.optimizer_tab.set_data_range(first, last)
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
        self.chart_view.set_data(df, symbol=symbol, timeframe=tf)
        self._range_label.setText(
            f"{symbol} {tf.value}:  {str(df['time'].min())[:10]} to "
            f"{str(df['time'].max())[:10]}  ({df.height:,} bars)"
        )

    async def _fetch_bars_for_chart(
        self,
        symbol: str,
        tf: Timeframe,
        start: datetime,
        end: datetime,
    ) -> pl.DataFrame:
        """``BarFetcher`` callable handed to ``ChartView`` so it can
        service lazy-load requests from the JS side.

        Opens its own short-lived ``BarRepository`` connection per
        call. Cheap enough at the ~200-bar-per-fetch chunk size; if
        profiling ever flags it we'd swap to a pooled connection.
        """
        async with BarRepository.from_settings() as repo:
            return await repo.get_bars(symbol, tf, start, end)

    # ─── slot routers ────────────────────────────────────────────────

    def _on_symbol_changed(self, symbol: str) -> None:
        self._current_symbol = symbol
        self.strategy_tester_tab.set_symbol(symbol)
        self.optimizer_tab.set_symbol(symbol)
        self._schedule_reload()

    def _on_timeframe_changed(self, tf: Timeframe) -> None:
        self._current_timeframe = tf
        self.strategy_tester_tab.set_timeframe(tf)
        self._schedule_reload()

    def _on_strategy_changed(self, name: str) -> None:
        self.strategy_tester_tab.select_strategy(name)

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
        self.strategy_tester_tab.set_strategies(self._discovered_strategies)
        self.optimizer_tab.set_strategies(self._discovered_strategies)

    def _show_no_data(self, symbol: str, tf: Timeframe) -> None:
        msg = (
            f"No bars in storage for {symbol} on the {tf.value} timeframe.\n\n"
            f"Run:\n"
            f"    tickforge ingest dukascopy --symbol {symbol} \\\n"
            f"        --path <DATA_DIR> --since YYYY-MM-DD --until YYYY-MM-DD"
        )
        self.chart_view.set_empty_state(msg)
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
        # Volume is rendered inside the lightweight-charts surface as a
        # sub-pane of the candle chart, so the standalone "Show Volume
        # Pane" toggle is no longer meaningful — the menu now opens
        # straight on the bottom-panel toggle.
        toggle_tabs = QAction("Show Bottom Panel", self, checkable=True)
        toggle_tabs.setChecked(self.bottom_tabs.isVisible())
        toggle_tabs.toggled.connect(self.bottom_tabs.setVisible)
        menu.addAction(toggle_tabs)
        toggle_fs = QAction("Fullscreen", self, checkable=True)
        toggle_fs.setChecked(self.isFullScreen())
        toggle_fs.toggled.connect(self._toggle_fullscreen)
        menu.addAction(toggle_fs)
        menu.addSeparator()
        about = QAction("About TickForge", self)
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
            "About TickForge",
            "<h2>TickForge</h2>"
            "<p>Python backtesting platform — Phase 4 GUI scaffold.</p>"
            "<p>Theme: dark with accent-blue highlights.</p>",
        )

    def _stub_indicators(self) -> None:
        QMessageBox.information(
            self,
            "Indicators",
            "The indicator editor is coming in Phase 8.\n\n"
            "For now, ctx.indicator() works inside strategies — "
            "see strategies/_test_sma_crossover.py.",
        )

    def _focus_strategy_tester(self) -> None:
        """Put the keyboard focus on the Backtest panel."""
        self.strategy_tester_tab.setFocus()

    def _show_bottom_tab(self, name: str) -> None:
        for i in range(self.bottom_tabs.count()):
            if self.bottom_tabs.tabText(i) == name:
                self.bottom_tabs.setCurrentIndex(i)
                return

    def _on_bottom_tab_changed(self, name: str) -> None:
        """The optimizer needs more height than the results table."""
        total = sum(self._outer_splitter.sizes())
        if total <= 0 or self._bottom_tabs_collapsed:
            return
        share = 0.65 if name == "Optimizer" else 0.35
        self._outer_splitter.setSizes([total - int(total * share), int(total * share)])

    # ─── Phase 5: backtest + replay ──────────────────────────────────

    def _mount_phase5_tabs(self) -> None:
        """Drop Strategy-Tester / Output content into their tab slots.

        Each real tab body is wrapped in a QScrollArea so when the
        user drags the outer splitter small, the tab content (e.g.
        the Strategy-Tester form, or the OptimizerTab's tall table +
        controls) becomes scrollable instead of being clipped or
        forcing the splitter to allocate a large minimum to bottom-
        tabs. The scroll area uses `setWidgetResizable(True)` so the
        content still expands to fill the body when the user pulls
        the splitter wide.
        """
        slots = self.bottom_tabs.tab_widgets
        for name, content in (
            ("Results", self._build_output_tab()),
            ("Optimizer", self.optimizer_tab),
        ):
            placeholder = slots.get(name)
            if placeholder is None:
                continue
            layout = placeholder.layout()
            if layout is None:
                from PySide6.QtWidgets import QVBoxLayout as _VBox  # noqa: PLC0415

                layout = _VBox(placeholder)
                layout.setContentsMargins(0, 0, 0, 0)
                placeholder.setLayout(layout)
            # Remove existing items (the "Coming in Phase X" label).
            while layout.count():
                item = layout.takeAt(0)
                w = item.widget() if item is not None else None
                if w is not None:
                    w.deleteLater()
            scroll = QScrollArea(placeholder)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setWidget(content)
            layout.addWidget(scroll)

    def _build_output_tab(self) -> QWidget:
        container = QWidget(self)
        layout = QSplitter(Qt.Orientation.Horizontal, container)
        layout.addWidget(self.metrics_view)
        layout.addWidget(self.trade_list_view)
        layout.setStretchFactor(0, 1)
        layout.setStretchFactor(1, 2)
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(layout)
        return container

    @qasync.asyncSlot(object)  # type: ignore[untyped-decorator]
    async def _on_run_requested(self, request: RunRequest) -> None:
        """Strategy-Tester handed us a config. Fetch bars + launch
        the BacktestRunner thread."""
        try:
            async with BarRepository.from_settings() as repo:
                info = await repo.symbol_info(request.symbol)
                s1_df = await repo.get_bars(
                    request.symbol, Timeframe.S1, request.start, request.end
                )
                primary_df = await repo.get_bars(
                    request.symbol, request.timeframe, request.start, request.end
                )
        except Exception as exc:  # pragma: no cover — DB-error path
            _log.exception("gui.strategy_tester.bars_fetch_failed")
            self.strategy_tester_tab.set_run_state(RunState.FAILED, f"Bar fetch failed: {exc}")
            return

        if s1_df.height == 0:
            self.strategy_tester_tab.set_run_state(
                RunState.FAILED,
                f"No 1s bars for {request.symbol} in the chosen range.",
            )
            return

        # Build the strategy with the parameter overrides.
        try:
            strategy = request.strategy_cls()
            for name, value in request.params.items():
                setattr(strategy, name, value)
        except Exception as exc:  # pragma: no cover — bad params path
            self.strategy_tester_tab.set_run_state(
                RunState.FAILED, f"Strategy construction failed: {exc}"
            )
            return

        s1_bars = list(TickAggregator.iter_bars(s1_df))
        primary_bars: list[Bar]
        if primary_df.height > 0:
            primary_bars = list(TickAggregator.iter_bars(primary_df))
        else:
            # Fallback: build primary bars from the 1s stream.
            builder = BarBuilder(symbol=request.symbol, timeframe=request.timeframe)
            primary_bars = []
            for sb in s1_bars:
                closed = builder.push_bar(sb)
                if closed is not None:
                    primary_bars.append(closed)

        self._replay_bars = primary_bars
        config = RunConfig(
            strategy=strategy,
            bars=s1_bars,
            symbol_info=info,
            primary_timeframe=request.timeframe,
            start=request.start,
            end=request.end,
            slippage=FixedTickSlippage(request.slippage_ticks),
            commission=PerContract(request.commission_per_contract),
        )
        runner = BacktestRunner(config, parent=self)
        runner.progressChanged.connect(self.strategy_tester_tab.set_progress)
        runner.progressDetail.connect(self.strategy_tester_tab.set_progress_detail)
        runner.runFinished.connect(self._on_run_finished)
        runner.runFailed.connect(self._on_run_failed)
        self._runner = runner
        self.strategy_tester_tab.set_run_state(RunState.RUNNING, "Running…")
        runner.start()

    def _on_run_finished(self, result: BacktestResult) -> None:
        self._show_bottom_tab("Results")
        # Reveal the replay surface. Splitter sizes don't auto-resize
        # when a hidden child becomes visible, so we re-apply explicit
        # sizes to give equity + (optionally) oscillator room. The
        # chart-stack proportions land around 50/15/25/10 — chart still
        # dominates, oscillator gets the smallest slice when on.
        self.equity_pane.setVisible(True)
        self.replay_controls.setVisible(True)

        # Equity curve into its pane.
        if result.equity_curve.height > 0:
            times = result.equity_curve["time"].to_list()
            values = result.equity_curve["equity"].to_list()
            self.equity_pane.set_full_curve(times, values)

        # Pre-compute indicator series and route by pane.
        bundle = (
            compute_indicator_series(
                indicator_cache=result.indicator_cache,
                primary_bars=self._replay_bars,
                primary_timeframe=self._current_timeframe,
            )
            if result.indicator_cache is not None
            else None
        )

        if bundle is not None and bundle.sub:
            x_times = [b.time for b in self._replay_bars]
            self.oscillator_pane.set_series(
                x_times=x_times,
                series_by_id={s.handle_id: s.values for s in bundle.sub},
            )
            self.oscillator_pane.setVisible(True)
            # Chart keeps most of the height.
            self._splitter.setSizes([700, 150, 110])
        else:
            self.oscillator_pane.setVisible(False)
            self._splitter.setSizes([780, 180, 0])

        # Bind to the replay controller FIRST. The controller's `load()`
        # fires an initial `tickChanged(0)` which routes to
        # `_on_replay_tick(0)` → `metrics_view.set_replay_position(t0)`
        # → both Output widgets filter their data to time = first bar.
        # If we populate the Output widgets BEFORE this, that initial
        # tick wipes them back to an "empty view" because every trade
        # exits *after* the first primary-TF bar.
        #
        # Order matters: replay.load() → load_result() / load_trades()
        # leaves the Output tab showing the FULL backtest result on
        # entry. The user sees metrics + the entire trade list straight
        # away; scrubbing the replay slider then re-filters via
        # `_on_replay_tick`.
        self.replay_controller.load(result=result, bars=self._replay_bars)

        # Output-tab data (populated AFTER replay.load so the initial
        # `tickChanged(0)` doesn't filter everything away — see comment
        # above).
        self.metrics_view.load_result(
            equity_curve=result.equity_curve,
            trades=result.trades,
            initial_cash=100_000.0,
        )
        self.trade_list_view.load_trades(result.trades)

        n_trades = len(result.trades)
        final_pnl = result.final_cash - 100_000.0
        sign = "+" if final_pnl >= 0 else "-"
        self.strategy_tester_tab.set_run_state(
            RunState.DONE,
            f"{n_trades} trades, {sign}${abs(final_pnl):,.2f}",
        )
        _log.info(
            "backtest.run.finished",
            n_trades=n_trades,
            final_cash=result.final_cash,
            metrics_rendered=True,
            trade_list_rows=self.trade_list_view._table.rowCount(),
        )

    def _on_run_failed(self, message: str) -> None:
        self.strategy_tester_tab.set_run_state(RunState.FAILED, message)

    def _on_trade_replay_requested(self, trade: Trade) -> None:
        """Sync signal-receiver for ``TradeListView.tradeReplayRequested``.

        Records the latest request synchronously (tests + UI both
        observe the side effect immediately) and schedules the async
        S1-bar fetch via :meth:`_begin_trade_replay`.
        """
        self._last_trade_replay_request = trade
        try:
            self._trade_replay_fetch_task = asyncio.ensure_future(self._begin_trade_replay(trade))
        except RuntimeError:
            # No running event loop (e.g. unit-test environment without
            # qasync). Tests that need the async path call
            # `_enter_trade_replay` directly with pre-built bars.
            _log.debug("gui.trade_replay.no_event_loop")

    async def _begin_trade_replay(self, trade: Trade) -> None:
        """Async: fetch S1 bars for the trade's window and hand off to
        :meth:`_enter_trade_replay`.

        Window: ``[trade.entry.time - lead, trade.exit.time + tail]``
        where lead/tail = max(60 s, 10x / 5x primary_tf.seconds). Tight
        enough that the fetch is cheap; loose enough for ~1 primary-TF
        bar of context on each side.
        """
        if self.replay_controller.result is None or not self._replay_bars:
            return

        primary_tf = self._replay_bars[0].timeframe
        lead = timedelta(seconds=max(60, 10 * primary_tf.seconds))
        tail = timedelta(seconds=max(60, 5 * primary_tf.seconds))
        window_start = trade.entry.time - lead
        window_end = trade.exit.time + tail

        try:
            async with BarRepository.from_settings() as repo:
                s1_df = await repo.get_bars(
                    trade.entry.symbol, Timeframe.S1, window_start, window_end
                )
        except Exception:
            _log.exception("gui.trade_replay.s1_fetch_failed")
            return

        if s1_df.height == 0:
            _log.warning(
                "gui.trade_replay.no_s1_bars",
                symbol=trade.entry.symbol,
                start=window_start.isoformat(),
                end=window_end.isoformat(),
            )
            return

        s1_bars = list(TickAggregator.iter_bars(s1_df))
        self._enter_trade_replay(trade, s1_bars=s1_bars, primary_tf=primary_tf)

    def _enter_trade_replay(
        self,
        trade: Trade,
        *,
        s1_bars: list[Bar],
        primary_tf: Timeframe,
        autoplay: bool = True,
    ) -> None:
        """Sync core of the trade-replay bootstrap.

        Pure state mutation + signal wiring. Tests bypass the async
        repo fetch by calling this directly with hand-crafted 1s bars.
        """
        if self.replay_controller.result is None:
            return
        sl_history, tp_history = _extract_sl_tp_history(
            self.replay_controller.result.event_log, trade
        )
        self._trade_replay_sl_history = sl_history
        self._trade_replay_tp_history = tp_history

        # Pause the full-replay timer so the two surfaces don't race
        # the chart pane.
        if self.replay_controller.is_playing:
            self.replay_controller.pause()

        self.chart_view.enter_trade_replay_mode(trade)

        # Pin the chart view to the trade window so the forming bar
        # grows visibly to the right (rather than the X axis collapsing
        # every tick to the latest single-candle span).
        x_min = s1_bars[0].time
        x_max = s1_bars[-1].time
        prices = [b.high for b in s1_bars] + [b.low for b in s1_bars]
        prices.extend([trade.entry.price, trade.exit.price])
        if sl_history:
            prices.extend(p for _, p in sl_history)
        if tp_history:
            prices.extend(p for _, p in tp_history)
        self.chart_view.set_replay_view_range(
            x_min=x_min,
            x_max=x_max,
            y_min=min(prices),
            y_max=max(prices),
        )

        # Pre-seed the SL/TP lines with the *initial* history values so
        # the user sees the bracket the moment they enter trade-replay,
        # even though the controller's first tickChanged is at idx 0 —
        # which is before trade.entry.time (the window leads the entry
        # by `lead`), so the controller wouldn't emit slLevelChanged
        # until the playhead crosses entry. Without this preview the
        # chart looks bracket-less until ~lead seconds into playback.
        if sl_history:
            self.chart_view.set_replay_sl_level(sl_history[0][1])
        if tp_history:
            self.chart_view.set_replay_tp_level(tp_history[0][1])

        cfg = TradeReplayConfig(
            trade=trade,
            s1_bars=s1_bars,
            higher_timeframe=primary_tf,
            sl_history=tuple(sl_history),
            tp_history=tuple(tp_history),
        )

        # Tear down any previous trade replay before instantiating a
        # fresh controller — the user may have clicked ▶ on a different
        # trade without exiting the prior replay.
        if self._trade_replay_controller is not None:
            self._trade_replay_controller.pause()
            self._trade_replay_controller.deleteLater()

        ctrl = TradeReplayController(self)
        ctrl.formingBarChanged.connect(self._on_trade_replay_forming_bar)
        ctrl.slLevelChanged.connect(self._on_trade_replay_sl_changed)
        ctrl.tpLevelChanged.connect(self._on_trade_replay_tp_changed)
        ctrl.tickChanged.connect(self._on_trade_replay_tick)
        ctrl.set_speed(ReplaySpeed.TEN)
        # Publish the controller BEFORE load() so the slots fired during
        # `load()` (formingBarChanged, slLevelChanged, tickChanged) see
        # `self._trade_replay_controller is not None` — without this the
        # initial chart-pane refresh is silently dropped and the chart
        # keeps showing the pre-replay candle set.
        self._trade_replay_controller = ctrl
        self.replay_controls.set_trade_replay_mode(True, trade_ctrl=ctrl)
        ctrl.load(cfg)
        if autoplay:
            ctrl.play()

    def _on_trade_replay_forming_bar(self, _bar: Bar | None) -> None:
        """Per-tick chart refresh while a Trade-Replay is active."""
        ctrl = self._trade_replay_controller
        if ctrl is None:
            return
        self.chart_view.set_replay_candles(ctrl.closed_higher_tf_bars, ctrl.forming_bar)

    def _on_trade_replay_tick(self, idx: int) -> None:
        """Drive the ReplayControls slider/time label from the trade
        controller while a Trade-Replay is active."""
        ctrl = self._trade_replay_controller
        if ctrl is None:
            return
        time_str = ctrl.current_time().strftime("%Y-%m-%d %H:%M:%S")
        self.replay_controls.set_trade_replay_position(
            time_str=time_str, idx=idx, total=ctrl.total_bars
        )

    def _on_trade_replay_sl_changed(self, price: float, _time: datetime) -> None:
        self.chart_view.set_replay_sl_level(price)

    def _on_trade_replay_tp_changed(self, price: float, _time: datetime) -> None:
        self.chart_view.set_replay_tp_level(price)

    def _on_exit_trade_replay_requested(self) -> None:
        """Tear down Trade-Replay-Mode and return to the full-replay view.

        Order matters:
        1. Pause + drop the trade-replay controller so no further
           formingBarChanged / slLevelChanged ticks land on the chart
           after we restore data.
        2. Tell ChartView to clear replay artefacts (SL/TP, markers).
        3. **Re-push the pre-replay primary-TF bars** so the candle
           series goes back from "trade-window only" to the full
           backtest data. JS can't restore this from a saved snapshot
           — lightweight-charts' ``candleSeries.data()`` returns
           tagged objects that ``setData`` silently drops on restore.
        4. Restore the chart's trade-marker overlay for whatever
           replay-position the full ReplayController is at.
        """
        if self._trade_replay_controller is not None:
            self._trade_replay_controller.pause()
            self._trade_replay_controller.deleteLater()
            self._trade_replay_controller = None
        self.chart_view.exit_trade_replay_mode()
        # Re-push the primary-TF bars. _replay_bars is the source of
        # truth for what the chart was showing before trade-replay
        # swapped in the trade-window candles.
        if self._replay_bars:
            from tickforge.data.types import BAR_SCHEMA  # noqa: PLC0415

            primary_df = pl.DataFrame(
                [
                    {
                        "time": b.time,
                        "symbol": b.symbol,
                        "timeframe": b.timeframe.value,
                        "open": b.open,
                        "high": b.high,
                        "low": b.low,
                        "close": b.close,
                        "volume": b.volume,
                        "tick_count": b.tick_count,
                        "buy_volume": b.buy_volume,
                        "sell_volume": b.sell_volume,
                        "vwap": b.vwap,
                    }
                    for b in self._replay_bars
                ],
                schema=BAR_SCHEMA,
            )
            self.chart_view.set_data(
                primary_df,
                symbol=self._replay_bars[0].symbol,
                timeframe=self._replay_bars[0].timeframe,
            )
            # Re-overlay the trade markers for the current replay
            # position. Without this the chart loses all trade arrows
            # after exiting a trade-replay session.
            ctrl = self.replay_controller
            if ctrl.result is not None and ctrl.total_bars > 0:
                self.chart_view.set_trade_markers(ctrl.trades_up_to_idx(ctrl.current_idx))
        self.replay_controls.set_trade_replay_mode(False)

    def _on_replay_tick(self, idx: int) -> None:
        if not self._replay_bars:
            return
        current_time = self._replay_bars[idx].time
        # Sub-panes.
        self.equity_pane.set_visible_idx(self._equity_idx_for_bar(idx))
        if self.oscillator_pane.series_ids:
            self.oscillator_pane.set_visible_idx(idx)
        # Trade markers — only those whose exit is <= current bar close.
        self.chart_view.set_trade_markers(self.replay_controller.trades_up_to_idx(idx))
        # Output widgets.
        self.metrics_view.set_replay_position(current_time)
        self.trade_list_view.set_replay_position(current_time)

    def _equity_idx_for_bar(self, bar_idx: int) -> int:
        """Convert a primary-bar index into the matching last-visible
        equity-curve sample index. Equity is per-second; primary bar
        idx covers ``timeframe.seconds`` of equity samples, so the
        equity cursor sits at ``(bar_idx + 1) * tf.seconds - 1``.
        """
        if not self._replay_bars:
            return 0
        tf_seconds = self._replay_bars[bar_idx].timeframe.seconds
        return (bar_idx + 1) * tf_seconds - 1

    # ─── QSettings ──────────────────────────────────────────────────

    def _settings(self) -> QSettings:
        return QSettings("TickForge", "TickForge")

    def _restore_geometry(self) -> None:
        s = self._settings()
        geom = s.value("ui2/geometry")
        if geom is not None:
            self.restoreGeometry(geom)
        state = s.value("ui2/state")
        if state is not None:
            self.restoreState(state)
        splitter_state = s.value("ui2/splitter")
        if splitter_state is not None:
            self._splitter.restoreState(splitter_state)
        sidebar_state = s.value("ui2/sidebar_splitter")
        if sidebar_state is not None:
            self._sidebar_splitter.restoreState(sidebar_state)
        outer_state = s.value("ui2/outer_splitter")
        if outer_state is not None:
            self._outer_splitter.restoreState(outer_state)
            # Defensive override happens in `showEvent`, not here: pre-
            # show the splitter has no real geometry yet, so any
            # `setSizes` we attempt now gets clamped by child minimums
            # and the override produces a useless result.
        # Restore the panel-collapse flags last so we don't fight the
        # restored splitter state. The icon rail only holds placeholders
        # and is hidden unless the user opened it — QSettings.value returns string "true"/"false"
        # on Linux but a real bool on macOS, so coerce explicitly.
        bottom_collapsed = _qsetting_bool(s.value("ui2/bottomTabsCollapsed"))
        side_collapsed = _qsetting_bool(s.value("ui2/sideToolbarCollapsed", True))
        if bottom_collapsed:
            self._apply_bottom_tabs_collapsed(True)
        self.top_bar.set_bottom_tabs_collapsed(bottom_collapsed)
        if side_collapsed:
            self._apply_side_toolbar_collapsed(True)
        self.top_bar.set_side_toolbar_collapsed(side_collapsed)

    def _save_geometry(self) -> None:
        s = self._settings()
        s.setValue("ui2/geometry", self.saveGeometry())
        s.setValue("ui2/state", self.saveState())
        s.setValue("ui2/splitter", self._splitter.saveState())
        s.setValue("ui2/sidebar_splitter", self._sidebar_splitter.saveState())
        s.setValue("ui2/outer_splitter", self._outer_splitter.saveState())
        s.setValue("ui2/bottomTabsCollapsed", self._bottom_tabs_collapsed)
        s.setValue("ui2/sideToolbarCollapsed", self._side_toolbar_collapsed)
        if self._current_symbol is not None:
            s.setValue("ui2/symbol", self._current_symbol)

    # ─── Panel-collapse toggles (BUG C) ─────────────────────────────

    def _on_bottom_tabs_toggled(self, collapsed: bool) -> None:
        self._apply_bottom_tabs_collapsed(collapsed)

    def _on_side_toolbar_toggled(self, collapsed: bool) -> None:
        self._apply_side_toolbar_collapsed(collapsed)

    def _apply_bottom_tabs_collapsed(self, collapsed: bool) -> None:
        if collapsed == self._bottom_tabs_collapsed:
            return
        if collapsed:
            # Remember the current split so un-collapse restores it.
            current = self._outer_splitter.sizes()
            if current and sum(current) > 0 and current[1] > 0:
                self._outer_sizes_when_expanded = list(current)
            # Hide bottom-tabs and reclaim its space for the chart-stack.
            self.bottom_tabs.setVisible(False)
            total = sum(self._outer_splitter.sizes()) or sum(self._outer_sizes_when_expanded)
            self._outer_splitter.setSizes([total, 0])
        else:
            self.bottom_tabs.setVisible(True)
            self._outer_splitter.setSizes(self._outer_sizes_when_expanded)
        self._bottom_tabs_collapsed = collapsed

    def _apply_side_toolbar_collapsed(self, collapsed: bool) -> None:
        if collapsed == self._side_toolbar_collapsed:
            return
        # QToolBar.setVisible flips the dock-area placement back/forth;
        # cleanest API for the user's "hide the icon rail entirely"
        # mental model.
        self.side_toolbar.setVisible(not collapsed)
        self._side_toolbar_collapsed = collapsed

    # ─── optimizer wiring ────────────────────────────────────────────

    @qasync.asyncSlot(object)  # type: ignore[untyped-decorator]
    async def _on_optimizer_run_requested(self, request: OptimizerRunRequest) -> None:
        """Drive a parameter sweep end-to-end.

        Workers==1 routes through `OptimizerRunner` (no parquet hop,
        no pool spawn). Workers>1 uses `PoolOptimizerRunner` which
        only works when we know the plugin dir for the workers to
        re-discover the strategy class on init. The auto-fallback
        path warns the user instead of silently downgrading.
        """
        if request.n_workers > 1 and self._strategies_dir is None:
            QMessageBox.warning(
                self,
                "Optimizer: Pool not available",
                "Multi-worker runs need a strategies directory so workers "
                "can re-discover the strategy class. Falling back to "
                "Workers=1.",
            )
            effective_workers = 1
        else:
            effective_workers = request.n_workers

        # Build the search space from the tab's RangeEditor. Validation
        # already happened on the Run-click; this is just the conversion.
        space = self.optimizer_tab._range_editor.build_search_space()

        # Build the optimizer + count expected trials. For Bayesian
        # with persist-Optuna, an SQLite storage URL goes under
        # Settings.optuna_dir so the dashboard subprocess can find it.
        optimizer = self._build_optimizer(request, space)
        n_planned = self._trial_budget(request, optimizer)

        self.optimizer_tab.reset_for_new_run(n_planned_trials=n_planned)
        self.optimizer_tab.set_state(OptimizerTabState.RUNNING, "Running optimization…")
        self.optimizer_tab.increment_in_flight(n_planned)

        # Build the runner. The asyncpg pool lives only for the duration
        # of this run -- the optimizer doesn't share the GUI's read pool
        # because it needs the numeric_as_float=False codec for some
        # writes (kept symmetric with the offline runner for safety).
        try:
            db_pool = await create_pool(min_size=1, max_size=4)
        except Exception as exc:  # pragma: no cover — wiring error
            self.optimizer_tab.set_state(OptimizerTabState.FAILED, f"DB connect failed: {exc}")
            return
        bar_repo = BarRepository(db_pool)
        opt_repo = OptimizerRepository(db_pool)

        slippage_ticks, commission_per_contract = self.strategy_tester_tab.costs()
        spec = RunSpec(
            strategy_cls=request.strategy_cls,
            symbol=request.symbol,
            start=request.start,
            end=request.end,
            search_space=space,
            objective=build_objective(request.objective_name),
            initial_cash=100_000.0,
            slippage=FixedTickSlippage(slippage_ticks),
            commission=PerContract(commission_per_contract),
        )

        def on_trial(trial: Trial) -> None:
            self.optimizer_tab.add_trial(trial)
            self.optimizer_tab.increment_in_flight(-1)

        try:
            if effective_workers == 1:
                runner_seq = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)
                self._optimizer_task = asyncio.create_task(
                    runner_seq.run(spec, optimizer, on_trial=on_trial)
                )
            else:
                # Plugin dir was validated above when workers > 1.
                assert self._strategies_dir is not None
                runner_pool = PoolOptimizerRunner(
                    bar_repo=bar_repo,
                    optimizer_repo=opt_repo,
                    plugin_dir=self._strategies_dir,
                )
                self._optimizer_task = asyncio.create_task(
                    runner_pool.run(spec, optimizer, n_workers=effective_workers, on_trial=on_trial)
                )
            await self._optimizer_task
        except asyncio.CancelledError:
            # User pressed Stop. The pool context manager called
            # shutdown(cancel_futures=True) so we're cleanly drained.
            self.optimizer_tab.set_state(OptimizerTabState.IDLE, "Stopped.")
        except Exception as exc:  # pragma: no cover — wiring/error path
            _log.exception("optimizer.run_failed")
            self.optimizer_tab.set_state(OptimizerTabState.FAILED, f"Failed: {exc}")
        else:
            self.optimizer_tab.set_state(OptimizerTabState.DONE, "Done.")
        finally:
            self._optimizer_task = None
            await db_pool.close()

    def _on_optimizer_stop_requested(self) -> None:
        """Cancel the running optimizer task.

        Cancellation propagates through the runner's pool context
        manager so already-submitted workers finish cleanly; the
        in-flight counter in the tab drains to zero via on_trial.
        """
        if self._optimizer_task is not None and not self._optimizer_task.done():
            self._optimizer_task.cancel()

    def _on_optimizer_replay_requested(self, trial: Trial) -> None:
        """User double-clicked a row. Cached trials get the
        confirmation dialog; live trials open the replay directly.

        Phase-5b-MVP scope: the actual "open replay" path is a stub
        -- the replay surface today is wired to a single backtest
        run, not to arbitrary historical runs. We log the intent and
        show a status hint instead of mis-wiring it.
        """
        if trial.status == "cached" and trial.backtest_run_id is not None:
            dlg = CacheHitReplayDialog(
                backtest_run_id=trial.backtest_run_id,
                trial_number=trial.trial_number,
                parent=self,
            )
            dlg.exec()
            if dlg.choice() is CacheHitChoice.RE_RUN_TRIAL:
                _log.info(
                    "optimizer.replay.rerun_trial_requested",
                    trial_number=trial.trial_number,
                )
                self.optimizer_tab._status_label.setText(
                    "Re-run trial: queue this with workers=1 then click Show in Replay again."
                )
                return
            if dlg.choice() is CacheHitChoice.OPEN_ORIGINAL:
                _log.info(
                    "optimizer.replay.open_original_requested",
                    backtest_run_id=trial.backtest_run_id,
                )
                self.optimizer_tab._status_label.setText(
                    f"Open original replay #{trial.backtest_run_id} — "
                    f"replay-surface wiring lands in Phase 5b+."
                )
                return
            # Cancelled.
            return
        _log.info("optimizer.replay.requested", trial_number=trial.trial_number)
        self.optimizer_tab._status_label.setText(
            f"Replay trial #{trial.trial_number} — replay-surface wiring lands in Phase 5b+."
        )

    def _on_optimizer_dashboard_clicked(self) -> None:
        """Launch optuna-dashboard against the current study's SQLite.

        Subprocess survives a single GUI session; killed on close().
        """
        if self._optimizer_study_path is None:
            QMessageBox.information(
                self,
                "Optuna Dashboard",
                "Dashboard requires a Bayesian run with 'Persist Optuna "
                "study' checked. Start such a run first.",
            )
            return
        from PySide6.QtCore import QProcess  # noqa: PLC0415

        if self._optimizer_dashboard_proc is None:
            proc = QProcess(self)
            proc.setProgram("optuna-dashboard")
            proc.setArguments([f"sqlite:///{self._optimizer_study_path}"])
            proc.start()
            self._optimizer_dashboard_proc = proc
        QMessageBox.information(
            self,
            "Optuna Dashboard",
            "Dashboard started at http://localhost:8080 (default). Open it in your browser.",
        )

    def _build_optimizer(self, request: OptimizerRunRequest, space: SearchSpace) -> Optimizer:
        """Construct the right Optimizer subclass for the request."""
        if request.method is OptimizerMethod.GRID:
            return GridSearchOptimizer(space)
        if request.method is OptimizerMethod.RANDOM:
            return RandomSearchOptimizer(space, n_trials=request.n_trials, seed=request.seed)
        # Bayesian: optionally persist the study to disk.
        storage: str | None = None
        if request.persist_optuna:
            optuna_dir = get_settings().optuna_dir.expanduser()
            optuna_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            study_name = f"{request.strategy_cls.__name__}_{request.symbol}_{ts}"
            self._optimizer_study_path = optuna_dir / f"{study_name}.db"
            storage = f"sqlite:///{self._optimizer_study_path}"
        else:
            self._optimizer_study_path = None
        return BayesianOptimizer(
            space,
            n_trials=request.n_trials,
            seed=request.seed,
            storage=storage,
            study_name=request.strategy_cls.__name__,
        )

    def _trial_budget(self, request: OptimizerRunRequest, optimizer: Optimizer) -> int:
        """How many trials this run will produce in the worst case.

        Grid: the space size (deterministic). Random / Bayesian: the
        configured n_trials. Used for progress-bar range + ETA.
        """
        if request.method is OptimizerMethod.GRID:
            size = optimizer.space.size()
            return size if size is not None else request.n_trials
        return request.n_trials


# ─── helpers ────────────────────────────────────────────────────────────────


def _qsetting_bool(value: object) -> bool:
    """Coerce a QSettings value to bool.

    QSettings returns strings on some platforms (Linux) and the native
    type on others (macOS). This normalises both so the rest of the code
    just sees `True`/`False`.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes", "on")
    return False


def _extract_sl_tp_history(
    event_log: EventLog,
    trade: Trade,
) -> tuple[list[tuple[datetime, float]], list[tuple[datetime, float]]]:
    """Pull the SL / TP timelines for ``trade`` out of the run's event log.

    Seeds from the ``BRACKET_SUBMITTED`` event whose ``parent_id`` matches
    ``trade.entry.order_id`` (initial SL = ``stop_price``, initial TP =
    ``target_price``). Then appends each ``ORDER_SL_TP_UPDATED`` for the
    same parent in chronological order. The bracket-submit event is the
    primary seed because that's the actual submit-time value; the
    fallback ``modify.old`` only kicks in if no ``BRACKET_SUBMITTED``
    event is present (e.g. brackets placed before this event type
    existed).

    Returns ``(sl_history, tp_history)`` sorted ascending by time.
    """
    sl_history: list[tuple[datetime, float]] = []
    tp_history: list[tuple[datetime, float]] = []
    parent_id = trade.entry.order_id

    for event in event_log:
        if (
            event.type is EventType.BRACKET_SUBMITTED
            and int(event.data.get("parent_id", -1)) == parent_id
        ):
            if not sl_history:
                sl_history.append((event.time, float(event.data["stop_price"])))
            if not tp_history:
                tp_history.append((event.time, float(event.data["target_price"])))
            continue
        if event.type is not EventType.ORDER_SL_TP_UPDATED:
            continue
        if int(event.data.get("parent_id", -1)) != parent_id:
            continue
        kind = event.data.get("kind")
        new_price = float(event.data["new"])
        old_price = float(event.data["old"])
        if kind == "sl":
            if not sl_history:
                sl_history.append((trade.entry.time, old_price))
            sl_history.append((event.time, new_price))
        elif kind == "tp":
            if not tp_history:
                tp_history.append((trade.entry.time, old_price))
            tp_history.append((event.time, new_price))
    return sl_history, tp_history
