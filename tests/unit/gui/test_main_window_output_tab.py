"""Regression tests for the Output-tab wiring after `BacktestRunner.runFinished`.

Bug: after PR #32 (lightweight-charts chart refactor) + PR #34
(resizable bottom-panel + QScrollArea wrap), the Output tab — which
hosts `MetricsView` and `TradeListView` — stayed visibly empty after
a backtest completed, even though the runner emitted `runFinished`
with a non-empty `BacktestResult`. The replay controller's slider
showed sensible numbers (e.g. ``1/8543``), proving the result was
produced; only the Output tab was blank.

Root cause: `_on_run_finished` populated the Output widgets and *then*
called ``replay_controller.load(...)``. The controller's ``load`` emits
an initial ``tickChanged(0)`` synchronously, which routes through
``_on_replay_tick(0)`` to ``MetricsView.set_replay_position(t0)`` and
``TradeListView.set_replay_position(t0)``. Both views filter their
cached data by ``t.exit.time <= cutoff`` — and since every trade exits
*after* the first primary-TF bar, the filter drops every row, leaving
both widgets empty.

Fix: reorder. ``replay_controller.load`` runs first; then
``load_result`` / ``load_trades`` populate the views with the FULL
result. The user sees metrics + the entire trade list immediately on
backtest completion; scrubbing the replay slider re-filters via
``_on_replay_tick`` as before.

These tests reproduce the bug at the level of the public widget
surface (``rowCount`` / value-label text) so a future regression that
re-introduces the ordering bug, or that breaks the load-result /
load-trades pipeline, fails loudly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
from PySide6.QtWidgets import QApplication, QWidget

from tickforge.backtest.engine import BacktestResult
from tickforge.backtest.event_log import EventLog
from tickforge.backtest.types import Fill, OrderSide, Position, Trade
from tickforge.data.types import Bar, Timeframe
from tickforge.gui.main_window import MainWindow


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, tzinfo=UTC) + timedelta(seconds=s)


def _fake_trade(i: int) -> Trade:
    """Round-trip trade entered at minute ``i`` and exited 30 s later."""
    entry = Fill(
        order_id=i,
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        price=100.0 + i,
        time=_t(i * 60),
        commission=0.0,
        slippage=0.0,
    )
    exit_fill = Fill(
        order_id=i + 1000,
        symbol="ES",
        side=OrderSide.SELL,
        qty=1,
        price=100.5 + i,
        time=_t(i * 60 + 30),
        commission=0.0,
        slippage=0.0,
    )
    return Trade(entry=entry, exit=exit_fill, qty=1, point_value=12.5)


def _build_result(n_trades: int = 5) -> BacktestResult:
    times = [_t(i) for i in range(120)]
    equity = [100_000.0 + i * 10 for i in range(120)]
    curve = pl.DataFrame({"time": times, "equity": equity})
    trades = [_fake_trade(i) for i in range(n_trades)]
    return BacktestResult(
        trades=trades,
        equity_curve=curve,
        event_log=EventLog(),
        metrics={},
        final_position=Position(symbol="ES"),
        final_cash=100_990.0,
        indicator_cache=None,
    )


def _primary_bars(n: int = 2) -> list[Bar]:
    return [
        Bar(
            time=_t(i * 60),
            symbol="ES",
            timeframe=Timeframe.M1,
            open=100.0 + i,
            high=100.5 + i,
            low=99.5 + i,
            close=100.25 + i,
            volume=100.0,
            tick_count=60,
        )
        for i in range(n)
    ]


def test_on_run_finished_populates_trade_list_with_all_trades(qapp: QApplication) -> None:
    """After `_on_run_finished`, `TradeListView` shows EVERY trade from
    the result — not zero. Pre-fix: the initial `tickChanged(0)` filter
    knocked rowCount back to 0."""
    win = MainWindow()
    try:
        result = _build_result(n_trades=5)
        win._replay_bars = _primary_bars(2)  # type: ignore[attr-defined]
        win._on_run_finished(result)
        # Public widget surface: the table reports 5 rows.
        assert win.trade_list_view._table.rowCount() == 5, (  # type: ignore[attr-defined]
            "trade list rendered "
            f"{win.trade_list_view._table.rowCount()} rows; expected 5 — "  # type: ignore[attr-defined]
            "the replay controller's initial tickChanged(0) is filtering "
            "trades back out (ordering regression in _on_run_finished)"
        )
        # Sanity: the cached trade list also matches.
        assert len(win.trade_list_view._full_trades) == 5  # type: ignore[attr-defined]
    finally:
        win.close()


def test_on_run_finished_populates_metrics_view_with_full_summary(qapp: QApplication) -> None:
    """After `_on_run_finished`, `MetricsView` reports the full trade
    count + final cash, not the empty-state ``—`` placeholders."""
    win = MainWindow()
    try:
        result = _build_result(n_trades=5)
        win._replay_bars = _primary_bars(2)  # type: ignore[attr-defined]
        win._on_run_finished(result)

        labels = win.metrics_view._value_labels  # type: ignore[attr-defined]
        assert labels["num_trades"].text() == "5", (
            f"metrics num_trades = {labels['num_trades'].text()!r}; "
            "expected '5' — the post-load tickChanged(0) is filtering "
            "metrics back to an empty state"
        )
        # Final cash + final equity make it through (non-placeholder).
        assert labels["final_cash"].text() != "—"
    finally:
        win.close()


def test_replay_scrub_filters_output_widgets(qapp: QApplication) -> None:
    """Don't lose the replay-cursor filter behaviour: scrubbing the
    replay controller forward must re-filter both Output widgets. This
    guards against a fix that simply removes the per-tick filter."""
    win = MainWindow()
    try:
        result = _build_result(n_trades=5)
        win._replay_bars = _primary_bars(10)  # type: ignore[attr-defined]
        win._on_run_finished(result)
        assert win.trade_list_view._table.rowCount() == 5  # type: ignore[attr-defined]

        # Walk the replay to a time after only 2 of the 5 trades have
        # exited. Trade i exits at t = i * 60 + 30; idx=2 → t=120 → only
        # trades 0 + 1 have exited (exit times 30 and 90 are <= 120).
        win.replay_controller.seek(2)
        # The cursor is now at the 3rd primary-TF bar.
        # set_replay_position uses `t.exit.time <= cutoff`.
        assert win.trade_list_view._table.rowCount() == 2, (  # type: ignore[attr-defined]
            "scrubbing the replay did not re-filter the trade list"
        )
    finally:
        win.close()


def test_trade_replay_request_signal_still_fires(qapp: QApplication) -> None:
    """Don't regress the Trade-Click → Trade-Replay-Mode flow. Clicking
    the ▶ cell in `TradeListView` after a run must emit
    `tradeReplayRequested`, which MainWindow listens to via
    `_on_trade_replay_requested` and stashes in
    `_last_trade_replay_request`."""
    win = MainWindow()
    try:
        result = _build_result(n_trades=3)
        win._replay_bars = _primary_bars(2)  # type: ignore[attr-defined]
        win._on_run_finished(result)

        # Click the play cell on row 0.
        win.trade_list_view._on_cell_clicked(0, 0)  # type: ignore[attr-defined]
        # MainWindow stashes the Trade synchronously; the async fetch
        # of S1 bars is scheduled if an event loop is running, but the
        # signal-receiver side-effect is observable either way.
        assert win._last_trade_replay_request is not None  # type: ignore[attr-defined]
        assert win._last_trade_replay_request.entry.order_id == 0  # type: ignore[attr-defined]
    finally:
        win.close()


def test_output_widgets_are_descendants_of_the_output_tab(qapp: QApplication) -> None:
    """Structural check: after `_mount_phase5_tabs`, `metrics_view` and
    `trade_list_view` are reachable from inside the Output tab body.
    This catches accidental re-parenting / instance-replacement during
    layout refactors (the kind of error PR #32 / #34 narrowly avoided)."""
    win = MainWindow()
    try:
        output_slot = win.bottom_tabs.tab_widgets["Results"]
        descendants = output_slot.findChildren(QWidget)
        assert win.metrics_view in descendants, (
            "MetricsView is not a child of the Output tab body — _mount_phase5_tabs wiring broke"
        )
        assert win.trade_list_view in descendants, (
            "TradeListView is not a child of the Output tab body — _mount_phase5_tabs wiring broke"
        )
    finally:
        win.close()
