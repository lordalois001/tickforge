"""Embedded chart view backed by lightweight-charts.

Drop-in replacement for the old ``ChartPane`` (pyqtgraph). Same public
signature so MainWindow / TradeReplayController hosting code does not
care which renderer is underneath:

* ``set_data(df, *, symbol, timeframe)`` — push candle/volume data.
* ``set_empty_state(message)`` — show the centred "no data" overlay.
* ``set_trade_markers(trades)`` — replace the marker layer; this
  takes over from the old TradeMarkerOverlay (pyqtgraph version).
* Trade-Replay surface: ``enter_trade_replay_mode(trade)`` /
  ``exit_trade_replay_mode()`` / ``set_replay_sl_level(price)`` /
  ``set_replay_tp_level(price)`` / ``set_replay_candles(closed,
  forming)`` / ``set_replay_view_range(...)``.

Lightweight-charts handles pan / zoom / cursor / time-scale formatting
natively (it *is* the TradingView renderer), so all the bespoke pyqtgraph
event filters, body-width pixel-guards, and cosmetic-pen tricks are
gone — they were the reason we're switching.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from importlib import resources
from typing import TYPE_CHECKING

import polars as pl
from PySide6.QtCore import QUrl
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QStackedLayout, QWidget

from tickforge.backtest.types import Trade
from tickforge.data.types import Bar, Timeframe
from tickforge.gui.chart_bridge import BarFetcher, ChartBridge
from tickforge.logging import get_logger

if TYPE_CHECKING:
    pass

__all__ = ["ChartView"]

_log = get_logger(__name__)


class ChartView(QWidget):
    """``QWebEngineView`` wrapper that renders candles via
    lightweight-charts. Public API matches the old ``ChartPane``."""

    def __init__(
        self,
        *,
        bar_fetcher: BarFetcher | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        # The bridge is the QObject that the JS-side `bridge` proxy
        # talks to. We keep it as an instance attribute so signal
        # connections survive past __init__.
        self._bridge = ChartBridge(bar_fetcher=bar_fetcher, parent=self)
        self._channel = QWebChannel(self)
        self._channel.registerObject("bridge", self._bridge)

        self._web_view = QWebEngineView(self)
        self._web_view.page().setWebChannel(self._channel)

        # Resolve the static asset directory inside the package. The
        # files (chart.html / chart.js / vendored bundle) ship as
        # package data via hatch's `packages = ["src/tickforge"]`
        # config, so `importlib.resources.files` works in both editable
        # and wheel installs.
        web_dir = resources.files("tickforge.gui.web")
        html_path = web_dir / "chart.html"
        # Convert to a `file://` URL so relative resource loads
        # (chart.js, lightweight-charts.standalone.production.js) work
        # inside the page.
        # `as_file` is required because the resource may live inside a
        # zipped wheel; on editable installs it's a no-op pointing at
        # the source path directly.
        with resources.as_file(html_path) as concrete:
            self._web_view.setUrl(QUrl.fromLocalFile(str(concrete)))

        # Chart-pane minimum-height — small enough that the user can
        # pull the bottom panel up to ~70% of the window (needed to
        # edit long strategy-parameter forms), big enough that a fat-
        # fingered drag can't reduce the chart to a few pixels.
        self.setMinimumHeight(120)

        layout = QStackedLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._web_view)
        self.setLayout(layout)

        # Trade-Replay state — mirrored on the Python side so callers
        # can introspect (e.g. tests that check
        # `chart_view.trade_replay_active`).
        self._trade_replay_active: bool = False

    # ─── public API (matches the old ChartPane signature) ─────────────

    def set_data(
        self,
        df: pl.DataFrame,
        *,
        symbol: str | None = None,
        timeframe: Timeframe | None = None,
    ) -> None:
        """Push candle + volume data to the JS chart.

        ``symbol`` and ``timeframe`` are required for lazy-load to work
        (the JS side passes them back through ``request_more_left``).
        For tests / one-shot renders that don't need lazy-load they
        default to empty strings / S1; the bridge then refuses the
        lazy-load slot at runtime if the fetcher needs real values.
        """
        if df.height == 0:
            self._bridge.push_empty_state("No bars to display.")
            return
        # Allow callers to skip the kwargs by sniffing the dataframe —
        # all our bar DataFrames carry symbol + timeframe columns per
        # ``BAR_SCHEMA``.
        if symbol is None and "symbol" in df.columns:
            symbol = str(df["symbol"][0])
        if timeframe is None and "timeframe" in df.columns:
            timeframe = Timeframe(df["timeframe"][0])
        if symbol is None or timeframe is None:
            raise ValueError(
                "ChartView.set_data: pass `symbol` + `timeframe`, or use a "
                "DataFrame in BAR_SCHEMA (the symbol/timeframe columns)"
            )
        self._bridge.push_set_data(df, symbol=symbol, timeframe=timeframe)

    def set_empty_state(self, message: str) -> None:
        """Show the centred 'no data — run `tickforge ingest …`' overlay."""
        self._bridge.push_empty_state(message)

    def clear(self) -> None:
        self._bridge.push_clear()

    def set_trade_markers(self, trades: Sequence[Trade]) -> None:
        """Replace the marker layer with arrows + exit dots for each
        trade. Takes over the role of the old ``TradeMarkerOverlay``."""
        self._bridge.push_trade_markers(trades)

    # ─── Trade-Replay-Mode (mirrors the old ChartPane API) ───────────

    @property
    def trade_replay_active(self) -> bool:
        return self._trade_replay_active

    def enter_trade_replay_mode(self, trade: Trade) -> None:
        if self._trade_replay_active:
            return
        self._trade_replay_active = True
        self._bridge.push_enter_trade_replay_mode(trade)

    def exit_trade_replay_mode(self) -> None:
        if not self._trade_replay_active:
            return
        self._trade_replay_active = False
        self._bridge.push_exit_trade_replay_mode()

    def set_replay_sl_level(self, price: float) -> None:
        self._bridge.push_sl_line(price)

    def set_replay_tp_level(self, price: float) -> None:
        self._bridge.push_tp_line(price)

    def set_replay_candles(
        self,
        closed_higher_tf_bars: list[Bar],
        forming_bar: Bar | None,
    ) -> None:
        """Per-tick chart refresh during a Trade-Replay animation.

        The closed bars stay where ``set_data`` put them on enter; we
        only need to push the in-progress forming bar each tick.
        Lightweight-charts' ``candleSeries.update`` either appends or
        updates-in-place based on whether the ``time`` matches an
        existing bar — exactly the semantics we need for a bar that
        grows over its bucket.
        """
        if forming_bar is None:
            return
        self._bridge.push_forming_bar(forming_bar)

    def set_replay_view_range(
        self,
        *,
        x_min: datetime,
        x_max: datetime,
        y_min: float,
        y_max: float,
    ) -> None:
        """No-op on the lightweight-charts backend.

        The native renderer fits the visible Y range to the X slice
        automatically, and pinning the X range mid-animation makes the
        chart feel sticky compared to TradingView's default behaviour.
        Kept as a method so the calling code in MainWindow doesn't
        need a feature flag.
        """
        # Intentionally unimplemented: lightweight-charts handles this.
        del x_min, x_max, y_min, y_max
