"""Smoke tests for `tradeview.backtest.engine.BacktestEngine.run_with_bars`.

The thorough scenario coverage lives in
`tests/integration/test_backtest_scenarios.py` (P2-9). Here we just verify
the engine wires up, the event-loop ordering invariant holds, and the
result object is shaped correctly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tradeview.backtest.engine import BacktestEngine, BacktestResult
from tradeview.backtest.types import OrderSide
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _s1_bar(t: datetime, price: float) -> Bar:
    return Bar(
        time=t,
        symbol="ES",
        timeframe=Timeframe.S1,
        open=price,
        high=price + 0.25,
        low=price - 0.25,
        close=price,
        volume=10.0,
        tick_count=5,
    )


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,  # → point_value 50
    )


def _bars(n: int, *, start_price: float = 100.0) -> list[Bar]:
    return [_s1_bar(_t(i), start_price + i * 0.1) for i in range(n)]


# ─── empty / no-op runs ─────────────────────────────────────────────────────


class _NoOpStrategy(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def test_run_with_no_bars_returns_clean_result() -> None:
    engine = BacktestEngine()
    res = engine.run_with_bars(_NoOpStrategy(), bars=[], symbol_info=_info())
    assert isinstance(res, BacktestResult)
    assert res.equity_curve.height == 0
    assert res.trades == []
    assert res.final_cash == 100_000.0
    assert res.final_position.is_flat()
    assert len(res.event_log) == 0


def test_run_with_bars_no_strategy_action_produces_flat_equity_curve() -> None:
    engine = BacktestEngine()
    bars = _bars(120)  # 2 minutes
    res = engine.run_with_bars(_NoOpStrategy(), bars=bars, symbol_info=_info())
    assert res.equity_curve.height == 120
    # No trades, equity stays at initial cash.
    assert res.final_cash == 100_000.0
    assert all(e == 100_000.0 for e in res.equity_curve["equity"].to_list())
    # 2 minutes → one M1 callback fires (at the second-minute boundary).
    assert res.metrics["num_trades"] == 0.0


# ─── reject S1 timeframe ────────────────────────────────────────────────────


class _S1Strategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.S1,)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def test_engine_rejects_s1_in_strategy_timeframes() -> None:
    engine = BacktestEngine()
    with pytest.raises(ValueError, match="must not include S1"):
        engine.run_with_bars(_S1Strategy(), bars=_bars(5), symbol_info=_info())


# ─── on_start / on_stop fire exactly once ───────────────────────────────────


class _LifecycleStrategy(Strategy):
    version = "0.1.0"

    def __init__(self) -> None:
        self.start_count = 0
        self.end_count = 0
        self.bar_count = 0

    def on_start(self, ctx: StrategyContext) -> None:
        self.start_count += 1

    def on_stop(self, ctx: StrategyContext) -> None:
        self.end_count += 1

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.bar_count += 1


def test_on_start_and_on_stop_each_fire_once() -> None:
    engine = BacktestEngine()
    strategy = _LifecycleStrategy()
    bars = _bars(180)  # 3 minutes → 3 M1 callbacks (after t=60, 120, 180)
    engine.run_with_bars(strategy, bars=bars, symbol_info=_info())
    assert strategy.start_count == 1
    assert strategy.end_count == 1
    # M1 bars [9:30:00..9:31:00), [9:31:00..9:32:00), [9:32:00..9:33:00)
    # Each closes when the FIRST s1_bar of the next bucket arrives.
    # First closes at t=60 (bar 9:31:00). Second at t=120. Third never closes
    # (bar at t=180 = 9:33:00 would close it; that's a 181st bar, we only have 180).
    assert strategy.bar_count == 2


# ─── latency invariant: order placed in on_bar fills against NEXT 1s bar ────


class _RecordingStrategy(Strategy):
    version = "0.1.0"

    def __init__(self) -> None:
        self.placed_at: list[datetime] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # Place a market buy on every M1 close.
        ctx.buy(qty=1)
        self.placed_at.append(ctx.now)


def test_order_placed_in_on_bar_fills_in_next_bar() -> None:
    """The order is placed at ctx.now = first M1 close (= start of t=60).
    The 1s bar at t=60 is processed BEFORE the order is placed; the bar at
    t=61 is the first one that can match it."""
    engine = BacktestEngine()
    strategy = _RecordingStrategy()
    bars = _bars(120)  # 2 minutes → at least one M1 callback at t=60
    res = engine.run_with_bars(strategy, bars=bars, symbol_info=_info())

    assert len(strategy.placed_at) >= 1
    first_order_time = strategy.placed_at[0]
    # Find the first fill
    fills = [e for e in res.event_log if e.type.value == "order_filled"]
    assert len(fills) >= 1
    first_fill_time = fills[0].time
    assert first_fill_time > first_order_time, (
        f"Fill at {first_fill_time} must be STRICTLY AFTER order placed at "
        f"{first_order_time} (latency invariant)"
    )


# ─── equity snapshot: one per 1s bar ───────────────────────────────────────


def test_equity_curve_has_one_snapshot_per_1s_bar() -> None:
    engine = BacktestEngine()
    bars = _bars(60)
    res = engine.run_with_bars(_NoOpStrategy(), bars=bars, symbol_info=_info())
    assert res.equity_curve.height == 60


# ─── close_open_positions_at_end ────────────────────────────────────────────


class _OpenOneAndHoldStrategy(Strategy):
    version = "0.1.0"

    def __init__(self) -> None:
        self.placed = False

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if not self.placed:
            ctx.buy(qty=1)
            self.placed = True


def test_open_position_remains_at_end_by_default() -> None:
    engine = BacktestEngine()
    bars = _bars(180)
    res = engine.run_with_bars(_OpenOneAndHoldStrategy(), bars=bars, symbol_info=_info())
    # Should remain long after the run ends.
    assert not res.final_position.is_flat()
    assert res.final_position.qty == 1


def test_close_open_positions_at_end_flattens() -> None:
    engine = BacktestEngine()
    bars = _bars(180)
    res = engine.run_with_bars(
        _OpenOneAndHoldStrategy(),
        bars=bars,
        symbol_info=_info(),
        close_open_positions_at_end=True,
    )
    assert res.final_position.is_flat()
    # One trade was produced by the synthetic flatten fill.
    assert len(res.trades) == 1


# ─── result metrics dict shape ──────────────────────────────────────────────


def test_result_metrics_contain_expected_keys() -> None:
    engine = BacktestEngine()
    res = engine.run_with_bars(_NoOpStrategy(), bars=_bars(120), symbol_info=_info())
    expected = {
        "sharpe",
        "sortino",
        "calmar",
        "max_drawdown",
        "drawdown_duration_seconds",
        "win_rate",
        "profit_factor",
        "avg_win",
        "avg_loss",
        "num_trades",
    }
    assert expected <= set(res.metrics.keys())


# ─── determinism (single-run reproducibility) ──────────────────────────────


def test_same_strategy_class_two_runs_produce_identical_results() -> None:
    """Engine determinism: same inputs → same outputs, bit-identical."""
    bars = _bars(180)
    info = _info()

    eng_a = BacktestEngine()
    res_a = eng_a.run_with_bars(_OpenOneAndHoldStrategy(), bars=bars, symbol_info=info)

    eng_b = BacktestEngine()
    res_b = eng_b.run_with_bars(_OpenOneAndHoldStrategy(), bars=bars, symbol_info=info)

    assert res_a.final_cash == res_b.final_cash
    assert res_a.final_position.qty == res_b.final_position.qty
    assert len(res_a.trades) == len(res_b.trades)
    assert res_a.equity_curve.equals(res_b.equity_curve)
    assert res_a.metrics == res_b.metrics


# ─── strategy can read history during callback ─────────────────────────────


class _HistoryReadingStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def __init__(self) -> None:
        self.observed_histories: list[int] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # Record how many closed bars we can see at this point
        h = ctx.history(Timeframe.M1, n=100)
        self.observed_histories.append(h.height)


def test_history_grows_monotonically_during_run() -> None:
    engine = BacktestEngine()
    strategy = _HistoryReadingStrategy()
    bars = _bars(240)  # 4 minutes → 3 M1 callbacks
    engine.run_with_bars(strategy, bars=bars, symbol_info=_info())
    # Each successive callback sees one more bar than the previous.
    assert strategy.observed_histories == [1, 2, 3]


# ─── side tracking ─────────────────────────────────────────────────────────


def test_sell_creates_short_position() -> None:
    engine = BacktestEngine()

    class _ShortOnce(Strategy):
        version = "0.1.0"

        def __init__(self) -> None:
            self.placed = False

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            if not self.placed:
                ctx.sell(qty=1)
                self.placed = True

    res = engine.run_with_bars(_ShortOnce(), bars=_bars(180), symbol_info=_info())
    assert res.final_position.qty == -1
    assert res.final_position.is_short()


# ─── side enum check (smoke) ───────────────────────────────────────────────


def test_buy_side_is_buy_enum() -> None:
    """Just keep OrderSide imported and referenced for clarity."""
    assert OrderSide.BUY.value == "buy"
