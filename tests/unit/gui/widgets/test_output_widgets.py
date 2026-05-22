"""MetricsView + TradeListView + OrderBookStub — Output-tab widgets."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from tradeview.backtest.types import Fill, OrderSide, Trade
from tradeview.gui.widgets.metrics_view import MetricsView
from tradeview.gui.widgets.order_book import OrderBookStub
from tradeview.gui.widgets.trade_list import TradeFilter, TradeListView


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _fill(*, side: OrderSide, price: float, time: datetime) -> Fill:
    return Fill(
        order_id=1,
        time=time,
        symbol="ES",
        side=side,
        qty=1,
        price=price,
        commission=1.25,
        slippage=0.0,
    )


def _trade(*, entry_time: datetime, exit_time: datetime, entry: float, exit_: float) -> Trade:
    return Trade(
        entry=_fill(side=OrderSide.BUY, price=entry, time=entry_time),
        exit=_fill(side=OrderSide.SELL, price=exit_, time=exit_time),
        qty=1,
        point_value=50.0,
    )


def _trades_sample() -> list[Trade]:
    return [
        _trade(entry_time=_t(0), exit_time=_t(60), entry=100.0, exit_=105.0),  # win
        _trade(entry_time=_t(120), exit_time=_t(180), entry=105.0, exit_=100.0),  # loss
        _trade(entry_time=_t(240), exit_time=_t(300), entry=100.0, exit_=110.0),  # win
    ]


def _curve_sample() -> pl.DataFrame:
    times = [_t(i) for i in range(0, 301)]
    values = [100_000.0 + (i * 1.0) for i in range(0, 301)]
    return pl.DataFrame(
        {"time": times, "equity": values},
        schema={"time": pl.Datetime("us", "UTC"), "equity": pl.Float64()},
    )


# ─── MetricsView ──────────────────────────────────────────────────────────


def test_metrics_view_initial_state_shows_dashes(qapp: object) -> None:
    view = MetricsView()
    # All values start as "—".
    for lbl in view._value_labels.values():  # type: ignore[attr-defined]
        assert lbl.text() == "—"


def test_metrics_view_load_and_set_cursor(qapp: object) -> None:
    view = MetricsView()
    view.load_result(
        equity_curve=_curve_sample(),
        trades=_trades_sample(),
        initial_cash=100_000.0,
    )
    # Without cursor: shows everything.
    assert view._value_labels["num_trades"].text() == "3"  # type: ignore[attr-defined]

    # Cursor mid-way: only first trade visible (closed at t=60).
    view.set_replay_position(_t(60))
    assert view._value_labels["num_trades"].text() == "1"  # type: ignore[attr-defined]

    # Cursor at end: everything again.
    view.set_replay_position(_t(300))
    assert view._value_labels["num_trades"].text() == "3"  # type: ignore[attr-defined]


def test_metrics_view_clear_resets(qapp: object) -> None:
    view = MetricsView()
    view.load_result(
        equity_curve=_curve_sample(),
        trades=_trades_sample(),
        initial_cash=100_000.0,
    )
    view.clear()
    for lbl in view._value_labels.values():  # type: ignore[attr-defined]
        assert lbl.text() == "—"


# ─── TradeListView ────────────────────────────────────────────────────────


def test_trade_list_load_shows_all_rows(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    assert view._table.rowCount() == 3  # type: ignore[attr-defined]


def test_trade_list_filter_profitable(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    view.set_filter(TradeFilter.PROFITABLE)
    assert view._table.rowCount() == 2  # type: ignore[attr-defined]


def test_trade_list_filter_lossy(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    view.set_filter(TradeFilter.LOSSY)
    assert view._table.rowCount() == 1  # type: ignore[attr-defined]


def test_trade_list_replay_cursor_slices(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    view.set_replay_position(_t(60))
    assert view._table.rowCount() == 1  # type: ignore[attr-defined]
    view.set_replay_position(_t(180))
    assert view._table.rowCount() == 2  # type: ignore[attr-defined]


def test_trade_list_filter_after_cursor_slice(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    view.set_replay_position(_t(180))  # 2 visible, 1 win + 1 loss
    view.set_filter(TradeFilter.PROFITABLE)
    assert view._table.rowCount() == 1  # type: ignore[attr-defined]


def test_trade_list_clear(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    view.clear()
    assert view._table.rowCount() == 0  # type: ignore[attr-defined]


# ─── TradeListView play-icon + tradeReplayRequested (Phase 5c Part 2) ─────


def test_trade_list_play_icon_column_exists_per_row(qapp: object) -> None:
    """Every visible row gets a ▶ play-icon item in column 0."""
    view = TradeListView()
    view.load_trades(_trades_sample())
    for r in range(view._table.rowCount()):  # type: ignore[attr-defined]
        play_item = view._table.item(r, 0)  # type: ignore[attr-defined]
        assert play_item is not None
        # icon set + non-empty tooltip
        assert not play_item.icon().isNull()
        assert play_item.toolTip() == "Replay this trade"


def test_trade_list_click_play_emits_trade_replay_requested(qapp: object) -> None:
    view = TradeListView()
    trades = _trades_sample()
    view.load_trades(trades)
    captured: list[Trade] = []
    view.tradeReplayRequested.connect(captured.append)

    # Click play on row 1 (the middle trade).
    view._on_cell_clicked(1, 0)  # type: ignore[attr-defined]
    assert len(captured) == 1
    assert captured[0] is trades[1]


def test_trade_list_click_non_play_column_does_not_emit(qapp: object) -> None:
    view = TradeListView()
    view.load_trades(_trades_sample())
    captured: list[Trade] = []
    view.tradeReplayRequested.connect(captured.append)

    # Click on a different column — should not trigger replay.
    for col in (1, 2, 3, 4, 5, 6, 7, 8):
        view._on_cell_clicked(0, col)  # type: ignore[attr-defined]
    assert captured == []


def test_trade_list_play_resolves_filtered_row_to_correct_trade(qapp: object) -> None:
    """After a filter narrows the table, the row indexes shift —
    clicking play on row 0 must still emit the right trade."""
    view = TradeListView()
    trades = _trades_sample()  # [win, loss, win]
    view.load_trades(trades)
    view.set_filter(TradeFilter.LOSSY)
    captured: list[Trade] = []
    view.tradeReplayRequested.connect(captured.append)

    # Only one row visible — the loss-trade (index 1 in original list).
    assert view._table.rowCount() == 1  # type: ignore[attr-defined]
    view._on_cell_clicked(0, 0)  # type: ignore[attr-defined]
    assert captured == [trades[1]]


def test_trade_list_play_resolves_replay_cursor_sliced_row(qapp: object) -> None:
    """Same idea but the slice comes from the replay cursor."""
    view = TradeListView()
    trades = _trades_sample()
    view.load_trades(trades)
    view.set_replay_position(_t(60))  # only trades[0] visible
    captured: list[Trade] = []
    view.tradeReplayRequested.connect(captured.append)

    view._on_cell_clicked(0, 0)  # type: ignore[attr-defined]
    assert captured == [trades[0]]


def test_trade_list_play_on_empty_row_is_a_noop(qapp: object) -> None:
    """Clicking a row outside the visible set must not crash or emit."""
    view = TradeListView()
    view.load_trades(_trades_sample())
    captured: list[Trade] = []
    view.tradeReplayRequested.connect(captured.append)

    view._on_cell_clicked(99, 0)  # type: ignore[attr-defined]
    view._on_cell_clicked(-1, 0)  # type: ignore[attr-defined]
    assert captured == []


# ─── OrderBookStub ────────────────────────────────────────────────────────


def test_order_book_stub_constructs(qapp: object) -> None:
    stub = OrderBookStub()
    # No-op API calls don't crash.
    stub.set_orders(None)
    stub.clear()


if __name__ == "__main__":
    pytest.main([__file__])
