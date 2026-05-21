"""Trade markers + hover tooltip overlay for the replay chart.

Three marker symbols, one per role:

* **▲ up-triangle** below the entry bar — long entry
* **▼ down-triangle** above the entry bar — short entry
* **✕ cross** at the exit price — exit (closes either side)

A ``pg.ScatterPlotItem`` is the right primitive here: it ships per-point
``hoverable`` hit-tests with sub-pixel snapping, supports custom symbols
with theme colours, and re-emits the underlying ``Trade`` object through
``data=`` so the hover handler can format a rich tooltip without any
extra bookkeeping. We don't roll a custom ``GraphicsObject`` like
:class:`CandlestickItem` because we want the hit-test for free — the
candles render once per bar, the markers need per-marker hover state.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pyqtgraph as pg
from PySide6.QtCore import QObject, Signal

from tradeview.backtest.types import OrderSide, Trade
from tradeview.gui.theme import colors

__all__ = ["TradeMarkerOverlay", "format_trade_tooltip"]


# Scatter symbol codes — pyqtgraph ships built-in `t` (triangle-up),
# `t1` (triangle-down), `x` (cross). We use the cross at exit so it
# reads as "trade ended" regardless of whether it was a long or short.
_SYMBOL_LONG_ENTRY = "t"
_SYMBOL_SHORT_ENTRY = "t1"
_SYMBOL_EXIT = "x"


def _format_price(price: float) -> str:
    """Trim trailing zeros without dropping meaningful precision.

    ``18045.25`` → ``"18045.25"``, ``110.00`` → ``"110"``,
    ``1.23456789`` → ``"1.2346"``. Equivalent to ``:.4f``-then-strip.
    Phase-8 may replace this with a per-symbol formatter using
    ``SymbolInfo.tick_size``; for now we don't have the symbol on
    :class:`Trade` so we use a sensible default.
    """
    s = f"{price:.4f}".rstrip("0").rstrip(".")
    return s or "0"


def format_trade_tooltip(trade: Trade) -> str:
    """One-line tooltip body for a hovered trade marker.

    Format: ``"Long 1 @ 18045.25 → Exit @ 18067.50 = +1112.50 ($+1110.00 net)"``.
    The gross P&L uses absolute price points (x point_value); the net
    figure subtracts both legs' commissions. We avoid the "R-multiple"
    column the Phase-5 spec mentions because :class:`Trade` doesn't carry
    SL info on its own — wiring that through belongs to Phase 8 when the
    drawing system surfaces brackets to the UI anyway.
    """
    side_word = "Long" if trade.side is OrderSide.BUY else "Short"
    sign = "+" if trade.gross_pnl >= 0 else "-"
    abs_gross = abs(trade.gross_pnl)
    abs_net = abs(trade.net_pnl)
    net_sign = "+" if trade.net_pnl >= 0 else "-"
    return (
        f"{side_word} {trade.qty} @ {_format_price(trade.entry.price)} → "
        f"Exit @ {_format_price(trade.exit.price)} = {sign}{abs_gross:.2f} "
        f"(${net_sign}{abs_net:.2f} net)"
    )


class TradeMarkerOverlay(QObject):
    """Owns the scatter-plot item that renders trade markers on a chart.

    Lifecycle:

    1. ``__init__(plot_widget)`` — attaches an empty scatter to the
       plot's view-box.
    2. ``set_trades(trades)`` — re-populates the marker set. Call this
       on every replay tick with the slice produced by
       ``ReplayController.trades_up_to_idx()``.

    Signals:

    * ``tradeHovered(str)`` — fires the formatted tooltip text when the
      mouse enters a marker; fires the empty string on leave.
    """

    tradeHovered = Signal(str)  # noqa: N815 — Qt signal convention

    def __init__(self, host: object) -> None:
        super().__init__()
        # Accept either a raw PlotWidget (tests) or our ChartPane
        # (which exposes a `plot_item` property). Falling back to
        # `host` itself covers the legacy PlotWidget path because
        # PlotWidget supports `addItem` directly.
        plot_target: Any = getattr(host, "plot_item", host)
        self._scatter: Any = pg.ScatterPlotItem(
            pxMode=True,
            hoverable=True,
            tip=None,  # we manage the tooltip text ourselves
            size=14,
            pen=pg.mkPen(colors.text_primary, width=1.0),
        )
        self._scatter.sigHovered.connect(self._on_hovered)
        plot_target.addItem(self._scatter)
        self._trades: list[Trade] = []

    # ─── public API ──────────────────────────────────────────────────────

    def set_trades(self, trades: Iterable[Trade]) -> None:
        """Replace the rendered marker set.

        Each :class:`Trade` produces three points: long/short entry, and
        an exit cross at its exit price. The point's ``data`` field
        carries the :class:`Trade` so the hover handler can format the
        tooltip from the same object the chart drew.
        """
        self._trades = list(trades)
        spots: list[dict[str, object]] = []
        for trade in self._trades:
            entry_x = trade.entry.time.timestamp()
            exit_x = trade.exit.time.timestamp()
            if trade.side is OrderSide.BUY:
                spots.append(
                    {
                        "pos": (entry_x, trade.entry.price),
                        "symbol": _SYMBOL_LONG_ENTRY,
                        "brush": pg.mkBrush(colors.bullish),
                        "data": trade,
                    }
                )
            else:
                spots.append(
                    {
                        "pos": (entry_x, trade.entry.price),
                        "symbol": _SYMBOL_SHORT_ENTRY,
                        "brush": pg.mkBrush(colors.bearish),
                        "data": trade,
                    }
                )
            # Exit marker — colour by P&L so winners pop and losers fade.
            exit_color = colors.bullish if trade.gross_pnl >= 0 else colors.bearish
            spots.append(
                {
                    "pos": (exit_x, trade.exit.price),
                    "symbol": _SYMBOL_EXIT,
                    "brush": pg.mkBrush(exit_color),
                    "data": trade,
                }
            )
        self._scatter.setData(spots)

    def clear(self) -> None:
        self.set_trades([])

    @property
    def trades(self) -> list[Trade]:
        """Currently rendered trades (after the last :meth:`set_trades`)."""
        return list(self._trades)

    # ─── internal ────────────────────────────────────────────────────────

    def _on_hovered(self, _scatter: object, points: Any, _ev: object) -> None:
        pts = list(points) if points is not None else []
        if not pts:
            self.tradeHovered.emit("")
            return
        # Use the first hovered point — at our marker density, only one
        # is hit at a time.
        first = pts[0]
        trade = first.data() if callable(first.data) else first.data
        if isinstance(trade, Trade):
            self.tradeHovered.emit(format_trade_tooltip(trade))
        else:
            self.tradeHovered.emit("")
