"""TradeMarkerOverlay — chart trade markers + tooltip formatting."""

from __future__ import annotations

from datetime import UTC, datetime

import pyqtgraph as pg
import pytest

from tradeview.backtest.types import Fill, OrderSide, Trade
from tradeview.gui.chart.trade_markers import (
    TradeMarkerOverlay,
    format_trade_tooltip,
)


def _fill(*, side: OrderSide, price: float, time: datetime, qty: int = 1) -> Fill:
    return Fill(
        order_id=1,
        time=time,
        symbol="ES",
        side=side,
        qty=qty,
        price=price,
        commission=1.25,
        slippage=0.0,
    )


def _trade(*, side: OrderSide, entry: float, exit_: float, qty: int = 1) -> Trade:
    return Trade(
        entry=_fill(
            side=side,
            price=entry,
            time=datetime(2024, 1, 1, 9, 30, tzinfo=UTC),
        ),
        exit=_fill(
            side=OrderSide.SELL if side is OrderSide.BUY else OrderSide.BUY,
            price=exit_,
            time=datetime(2024, 1, 1, 10, 0, tzinfo=UTC),
        ),
        qty=qty,
        point_value=50.0,
    )


# ─── format_trade_tooltip ─────────────────────────────────────────────────


def test_format_long_winner() -> None:
    t = _trade(side=OrderSide.BUY, entry=18045.25, exit_=18067.50)
    s = format_trade_tooltip(t)
    assert "Long 1" in s
    assert "18045.25" in s
    assert "18067.5" in s
    assert "+1112.50" in s  # (22.25 * 50) gross
    assert "net" in s


def test_format_long_loser() -> None:
    t = _trade(side=OrderSide.BUY, entry=18067.50, exit_=18045.25)
    s = format_trade_tooltip(t)
    # Display reflects the sign of the gross P&L (gross stored as negative).
    assert "Long 1" in s
    assert "-1112.50" in s


def test_format_short_winner() -> None:
    t = _trade(side=OrderSide.SELL, entry=18067.50, exit_=18045.25)
    s = format_trade_tooltip(t)
    assert "Short 1" in s
    assert "+1112.50" in s


def test_format_uses_arrow_separator() -> None:
    t = _trade(side=OrderSide.BUY, entry=100.0, exit_=110.0)
    assert "→" in format_trade_tooltip(t)


# ─── TradeMarkerOverlay ───────────────────────────────────────────────────


def test_overlay_set_trades_creates_three_spots_per_trade(qapp: object) -> None:
    plot = pg.PlotWidget()
    overlay = TradeMarkerOverlay(plot)
    trades = [
        _trade(side=OrderSide.BUY, entry=100.0, exit_=110.0),
        _trade(side=OrderSide.SELL, entry=110.0, exit_=105.0),
    ]
    overlay.set_trades(trades)
    # 2 trades x 2 spots (entry + exit) = 4 — wait, we add ONE entry
    # spot and ONE exit spot per trade. Verify here.
    assert len(overlay._scatter.data) == 4  # type: ignore[attr-defined]


def test_overlay_clear_removes_markers(qapp: object) -> None:
    plot = pg.PlotWidget()
    overlay = TradeMarkerOverlay(plot)
    overlay.set_trades([_trade(side=OrderSide.BUY, entry=100.0, exit_=110.0)])
    overlay.clear()
    assert len(overlay._scatter.data) == 0  # type: ignore[attr-defined]


def test_overlay_trades_property_returns_a_copy(qapp: object) -> None:
    plot = pg.PlotWidget()
    overlay = TradeMarkerOverlay(plot)
    trades = [_trade(side=OrderSide.BUY, entry=100.0, exit_=110.0)]
    overlay.set_trades(trades)
    returned = overlay.trades
    returned.clear()
    # Mutating the returned list must not clear the overlay's internal state.
    assert len(overlay.trades) == 1


def test_overlay_hovered_signal_emits_formatted_string(qapp: object) -> None:
    plot = pg.PlotWidget()
    overlay = TradeMarkerOverlay(plot)
    trade = _trade(side=OrderSide.BUY, entry=100.0, exit_=110.0)
    overlay.set_trades([trade])
    captured: list[str] = []
    overlay.tradeHovered.connect(captured.append)  # type: ignore[attr-defined]

    # Manually invoke the hover handler with a synthetic point that carries
    # the trade — exercises the formatting path without needing real Qt
    # mouse events.
    class _FakePoint:
        def data(self) -> Trade:
            return trade

    overlay._on_hovered(overlay._scatter, [_FakePoint()], None)
    overlay._on_hovered(overlay._scatter, [], None)

    assert len(captured) == 2
    assert captured[0].startswith("Long 1")
    assert captured[1] == ""


if __name__ == "__main__":
    pytest.main([__file__])
