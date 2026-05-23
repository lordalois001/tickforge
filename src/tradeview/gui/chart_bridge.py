"""Python ↔ JavaScript bridge for the lightweight-charts chart view.

Owns the QWebChannel-exposed ``QObject`` that the embedded ``chart.js``
talks to. The split is asymmetric:

* **Python → JS** (the common case): every push from Python goes
  through the ``chartCommand(name, payload_json)`` signal. The JS side
  has a single dispatch table that turns each command into a
  lightweight-charts API call.
* **JS → Python** (rare): two slots only — ``request_init()`` (JS
  signals the channel is ready) and ``request_more_left(...)`` (lazy
  load older bars). Both are fire-and-forget; Python responds via a
  follow-up ``chartCommand`` emit.

This shape keeps Python the single source of truth for bars (per the
"Sekunden-Granularität" architecture invariant in CLAUDE.md — only
Python touches BarRepository, JS only renders).

The bridge is a thin layer over a host-supplied
:class:`BarFetcher` callable. Construction:

    bridge = ChartBridge(bar_fetcher=lambda sym, tf, s, e: repo.get_bars(...))

is intentionally framework-light so the bridge can be tested with a
plain async function instead of standing up a real BarRepository.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import polars as pl
from PySide6.QtCore import QObject, Signal, Slot

from tradeview.backtest.types import OrderSide, Trade
from tradeview.data.types import Bar, Timeframe
from tradeview.gui.theme import colors
from tradeview.logging import get_logger

__all__ = ["BarFetcher", "ChartBridge"]

_log = get_logger(__name__)


# Type alias for the host-supplied bar fetcher. The host (MainWindow)
# binds it to a real `BarRepository.get_bars` call; tests pass a stub.
BarFetcher = Callable[
    [str, Timeframe, datetime, datetime],
    Awaitable[pl.DataFrame],
]


@dataclass(frozen=True, slots=True)
class _MarkerPayload:
    """Internal shape mirroring lightweight-charts' marker dict."""

    time: int  # unix seconds (lightweight-charts native form)
    position: str  # "aboveBar" | "belowBar" | "inBar"
    color: str
    shape: str  # "arrowUp" | "arrowDown" | "circle" | "square"
    text: str


class ChartBridge(QObject):
    """``QObject`` exposed to the embedded chart.js via ``QWebChannel``.

    Lifecycle:
        1. ``ChartView`` constructs the bridge with a ``bar_fetcher``.
        2. ``ChartView`` registers the bridge on the channel under the
           name ``"bridge"``.
        3. The page loads; ``chart.js`` opens the channel and calls
           :meth:`request_init`.
        4. ``request_init`` emits ``chartCommand("init", {theme: ...})``
           — the JS side initialises the chart with our theme.
        5. The host pushes data via :meth:`push_set_data` and so on;
           the bridge serialises each call into a ``chartCommand``.

    All signal emissions carry JSON-serialised payloads — keeps the
    JS side ignorant of Qt types and makes the wire format easy to
    inspect / fake in tests.
    """

    chartCommand = Signal(str, str)  # noqa: N815 — Qt signal convention
    """Push a command to the JS side. Payload is a JSON-serialised dict;
    JS dispatches by ``name``."""

    def __init__(
        self, *, bar_fetcher: BarFetcher | None = None, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._bar_fetcher = bar_fetcher
        # Remembered context for the most recent push_set_data so
        # lazy-load knows which symbol/timeframe to fetch.
        self._current_symbol: str | None = None
        self._current_timeframe: Timeframe | None = None
        # Strong reference to the in-flight lazy-load task — without
        # this, asyncio may garbage-collect the awaitable mid-execution
        # (ruff RUF006).
        self._lazy_load_task: asyncio.Task[None] | None = None

    # ─── JS → Python slots (fire-and-forget) ─────────────────────────

    @Slot()
    def request_init(self) -> None:
        """Called once from JS when the channel handshake completes.

        Emits the ``init`` command with the active theme so the JS side
        can configure the chart background / grid / candle colours to
        match the rest of the Qt UI.
        """
        self.chartCommand.emit("init", json.dumps({"theme": _theme_payload()}))

    @Slot(str, str, str)
    def request_more_left(self, symbol: str, timeframe_value: str, oldest_iso: str) -> None:
        """Lazy-load handler. JS calls this when the user pans within
        ``LAZY_LOAD_TRIGGER_BARS`` of the leftmost loaded bar.

        Schedules an async DB fetch via ``asyncio.ensure_future`` so the
        slot itself returns immediately (the call comes in on the Qt
        main thread; blocking the DB query here would hang the UI).
        Pushes the result back via :meth:`push_append_left`.
        """
        if self._bar_fetcher is None:
            _log.warning("chart_bridge.lazy_load.no_fetcher")
            return
        try:
            tf = Timeframe(timeframe_value)
        except ValueError:
            _log.warning("chart_bridge.lazy_load.bad_timeframe", value=timeframe_value)
            return
        try:
            oldest = datetime.fromisoformat(oldest_iso.replace("Z", "+00:00"))
        except ValueError:
            _log.warning("chart_bridge.lazy_load.bad_iso", value=oldest_iso)
            return
        # Fetch ~200 more bars to the left in one go. The window size
        # is tied to tf so the call is symmetric whatever timeframe
        # the chart is showing.
        from datetime import timedelta  # noqa: PLC0415

        span = timedelta(seconds=tf.seconds * 200)
        start = oldest - span
        try:
            self._lazy_load_task = asyncio.ensure_future(
                self._lazy_load_and_push(symbol, tf, start, oldest)
            )
        except RuntimeError:
            _log.warning("chart_bridge.lazy_load.no_event_loop")

    async def _lazy_load_and_push(
        self,
        symbol: str,
        tf: Timeframe,
        start: datetime,
        end: datetime,
    ) -> None:
        try:
            assert self._bar_fetcher is not None  # narrowing for type-checker
            df = await self._bar_fetcher(symbol, tf, start, end)
        except Exception:
            _log.exception("chart_bridge.lazy_load.fetch_failed")
            return
        bars = _df_to_bar_payload(df)
        self.push_append_left(bars)

    # ─── Python → JS commands (host-facing helpers) ──────────────────

    def push_set_data(
        self,
        df: pl.DataFrame,
        *,
        symbol: str,
        timeframe: Timeframe,
    ) -> None:
        """Replace the chart's candle + volume series with ``df``.

        ``df`` is expected to be in BAR_SCHEMA shape. Remembers
        ``(symbol, timeframe)`` so the lazy-load slot has the right
        context for the next ``request_more_left`` call.
        """
        self._current_symbol = symbol
        self._current_timeframe = timeframe
        bars = _df_to_bar_payload(df)
        payload = {
            "symbol": symbol,
            "timeframe": timeframe.value,
            "bars": bars,
        }
        self.chartCommand.emit("set_data", json.dumps(payload))

    def push_append_left(self, bars: list[dict[str, Any]]) -> None:
        """Prepend a batch of older bars to the existing series."""
        self.chartCommand.emit("append_left", json.dumps({"bars": bars}))

    def push_empty_state(self, message: str) -> None:
        self.chartCommand.emit("set_empty_state", json.dumps({"message": message}))

    def push_clear(self) -> None:
        self.chartCommand.emit("clear", json.dumps({}))

    def push_sl_line(self, price: float, *, color: str | None = None) -> None:
        self.chartCommand.emit(
            "set_sl_line",
            json.dumps({"price": price, "color": color or colors.bearish}),
        )

    def push_tp_line(self, price: float, *, color: str | None = None) -> None:
        self.chartCommand.emit(
            "set_tp_line",
            json.dumps({"price": price, "color": color or colors.bullish}),
        )

    def push_remove_sl_line(self) -> None:
        self.chartCommand.emit("remove_sl_line", json.dumps({}))

    def push_remove_tp_line(self) -> None:
        self.chartCommand.emit("remove_tp_line", json.dumps({}))

    def push_trade_markers(self, trades: Sequence[Trade]) -> None:
        """Replace all trade markers with the given trade list.

        Lightweight-charts wants markers sorted by ``time`` ascending —
        ``setMarkers`` raises otherwise. We sort here so callers don't
        have to worry about it.
        """
        markers: list[dict[str, Any]] = []
        for trade in trades:
            markers.append(_entry_marker_payload(trade))
            markers.append(_exit_marker_payload(trade))
        markers.sort(key=lambda m: m["time"])
        self.chartCommand.emit("set_markers", json.dumps({"markers": markers}))

    def push_replay_candles(self, bars: list[Bar]) -> None:
        """Push the closed higher-TF bars + the forming bar (last
        element) as a single setData payload to the chart. JS replaces
        the candle/volume series wholesale so update()'s
        "cannot-update-older-time" error doesn't fire mid-replay.

        The chart's pre-replay data is saved by JS in
        ``enter_trade_replay_mode`` and restored in
        ``exit_trade_replay_mode``.
        """
        payload = {
            "bars": [
                {
                    "time": int(b.time.timestamp()),
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                }
                for b in bars
            ]
        }
        self.chartCommand.emit("replay_candles", json.dumps(payload))

    def push_forming_bar(self, bar: Bar) -> None:
        """Real-time forming-bar update (Trade-Replay live animation)."""
        payload = {
            "time": int(bar.time.timestamp()),
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
        }
        self.chartCommand.emit("push_forming_bar", json.dumps(payload))

    def push_enter_trade_replay_mode(self, trade: Trade) -> None:
        payload = {
            "trade": {
                "entry_time": int(trade.entry.time.timestamp()),
                "entry_price": trade.entry.price,
                "exit_time": int(trade.exit.time.timestamp()),
                "exit_price": trade.exit.price,
                "side": trade.side.value,
            }
        }
        self.chartCommand.emit("enter_trade_replay_mode", json.dumps(payload))

    def push_exit_trade_replay_mode(self) -> None:
        self.chartCommand.emit("exit_trade_replay_mode", json.dumps({}))

    def push_set_replay_view_range(self, t_min: int, t_max: int) -> None:
        """Pin the chart's visible X range to the trade window so the
        forming bar + SL/TP lines are actually on screen. Without this
        a 1-month chart leaves the trade visible as a single pixel.
        Times are unix seconds (lightweight-charts' UTC business-day
        time format)."""
        payload = {"t_min": t_min, "t_max": t_max}
        self.chartCommand.emit("set_replay_view_range", json.dumps(payload))


# ─── helpers ────────────────────────────────────────────────────────


def _theme_payload() -> dict[str, str]:
    """Subset of ``theme.colors`` the chart needs for initialisation."""
    return {
        "bg_primary": colors.bg_primary,
        "bg_elevated": colors.bg_elevated,
        "text_primary": colors.text_primary,
        "text_secondary": colors.text_secondary,
        "border_subtle": colors.border_subtle,
        "bullish": colors.bullish,
        "bearish": colors.bearish,
    }


def _df_to_bar_payload(df: pl.DataFrame) -> list[dict[str, Any]]:
    """Serialise a BAR_SCHEMA DataFrame into the JSON-friendly list
    of dicts lightweight-charts expects.

    Time is emitted as **unix seconds** (int) — lightweight-charts'
    native form for intraday data.
    """
    if df.height == 0:
        return []
    out: list[dict[str, Any]] = []
    for row in df.iter_rows(named=True):
        ts: datetime = row["time"]
        out.append(
            {
                "time": int(ts.timestamp()),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]) if row["volume"] is not None else None,
            }
        )
    return out


def _entry_marker_payload(trade: Trade) -> dict[str, Any]:
    """Marker dict for the trade's entry fill.

    ``arrowUp`` below the bar for a long entry, ``arrowDown`` above for
    a short — TradingView convention. Colour matches the side's
    direction so the marker reads at a glance even without the body.
    """
    is_long = trade.side is OrderSide.BUY
    return {
        "time": int(trade.entry.time.timestamp()),
        "position": "belowBar" if is_long else "aboveBar",
        "color": colors.bullish if is_long else colors.bearish,
        "shape": "arrowUp" if is_long else "arrowDown",
        "text": f"{trade.side.value.upper()} {trade.qty} @ {trade.entry.price:.2f}",
    }


def _exit_marker_payload(trade: Trade) -> dict[str, Any]:
    """Marker dict for the trade's exit fill — coloured by P&L sign."""
    profitable = trade.gross_pnl >= 0
    return {
        "time": int(trade.exit.time.timestamp()),
        "position": "aboveBar" if trade.side is OrderSide.BUY else "belowBar",
        "color": colors.bullish if profitable else colors.bearish,
        "shape": "circle",
        "text": f"Exit @ {trade.exit.price:.2f} ({'+' if profitable else ''}{trade.gross_pnl:.2f})",
    }
