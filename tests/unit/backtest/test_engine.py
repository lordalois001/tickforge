"""Smoke tests for `tickforge.backtest.engine.BacktestEngine.run_with_bars`.

The thorough scenario coverage lives in
`tests/integration/test_backtest_scenarios.py` (P2-9). Here we just verify
the engine wires up, the event-loop ordering invariant holds, and the
result object is shaped correctly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tickforge.backtest.engine import BacktestEngine, BacktestResult
from tickforge.backtest.types import OrderSide
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext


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


# ─── Phase-3: warmup_bars ──────────────────────────────────────────────────


class _WarmupRecorder(Strategy):
    version = "0.1.0"
    warmup_bars = 2

    def __init__(self) -> None:
        self.events: list[tuple[str, datetime]] = []

    def on_start(self, ctx: StrategyContext) -> None:
        self.events.append(("start", ctx.now))

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.events.append(("bar", ctx.now))

    def on_stop(self, ctx: StrategyContext) -> None:
        self.events.append(("stop", ctx.now))


def test_warmup_bars_delays_on_start_and_first_on_bar() -> None:
    """With warmup_bars=2 on a strategy whose primary TF is M1, neither
    on_start nor on_bar fires before the 2nd M1 callback. After the 2nd
    M1 close, on_start fires once; subsequent M1 closes fire on_bar."""
    engine = BacktestEngine()
    strategy = _WarmupRecorder()
    # 300 s1 bars (t=0..299) → 4 M1 callbacks at the close of each M1 bucket,
    # which happens when the FIRST s1_bar of the next bucket arrives. So
    # closes occur at t=60, 120, 180, 240.
    bars = _bars(300)
    engine.run_with_bars(strategy, bars=bars, symbol_info=_info())
    # First two M1 closes consumed by warmup. Then start, then 2 bars
    # (3rd and 4th M1 close), then stop.
    types = [e[0] for e in strategy.events]
    assert types == ["start", "bar", "bar", "stop"]


def test_warmup_not_completed_means_no_on_start_no_on_stop() -> None:
    engine = BacktestEngine()
    strategy = _WarmupRecorder()  # warmup_bars=2
    # 100 s1 bars → only 1 M1 callback at t=60. Warmup never completes.
    bars = _bars(100)
    engine.run_with_bars(strategy, bars=bars, symbol_info=_info())
    assert strategy.events == []


# ─── Phase-3: indicator-cache wiring ───────────────────────────────────────


class _SMAReader(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def __init__(self) -> None:
        self.values_seen: list[float | None] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        sma = ctx.indicator("sma", period=2)
        self.values_seen.append(sma.value)


def test_indicator_cache_updates_each_bar() -> None:
    engine = BacktestEngine()
    strategy = _SMAReader()
    bars = _bars(180)  # 3 M1 closes (at t=60, 120, 180? — last may not close).
    engine.run_with_bars(strategy, bars=bars, symbol_info=_info())
    # First M1 close: SMA(period=2) has 1 sample → None.
    # Second M1 close: 2 samples → numeric value.
    assert strategy.values_seen[0] is None
    assert strategy.values_seen[1] is not None


# ─── Phase-3: on_fill callback ─────────────────────────────────────────────


class _FillRecorder(Strategy):
    version = "0.1.0"

    def __init__(self) -> None:
        self.fills: list[tuple[int, float, OrderSide]] = []
        self.placed = False

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if not self.placed:
            ctx.buy(qty=1)
            self.placed = True

    def on_fill(self, ctx: StrategyContext, fill, trade) -> None:  # type: ignore[no-untyped-def]
        self.fills.append((fill.qty, fill.price, fill.side))


def test_on_fill_fires_after_apply_fill() -> None:
    engine = BacktestEngine()
    strategy = _FillRecorder()
    engine.run_with_bars(strategy, bars=_bars(180), symbol_info=_info())
    assert len(strategy.fills) == 1
    qty, _price, side = strategy.fills[0]
    assert qty == 1
    assert side is OrderSide.BUY


class _ReversalStrategy(Strategy):
    version = "0.1.0"

    def __init__(self) -> None:
        self.long_done = False
        self.reverse_done = False
        self.fills: list[tuple[OrderSide, int]] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if not self.long_done:
            ctx.buy(qty=1)
            self.long_done = True
        elif not self.reverse_done and ctx.position().qty == 1:
            # Reverse: sell 2 → close +1, open -1
            ctx.sell(qty=2)
            self.reverse_done = True

    def on_fill(self, ctx: StrategyContext, fill, trade) -> None:  # type: ignore[no-untyped-def]
        self.fills.append((fill.side, fill.qty))


def test_on_fill_reversal_is_split_into_two_calls() -> None:
    """A 2-lot sell while long 1 reverses to short 1: spec requires two
    on_fill calls — close (qty=1) then open (qty=1)."""
    engine = BacktestEngine()
    strategy = _ReversalStrategy()
    engine.run_with_bars(strategy, bars=_bars(360), symbol_info=_info())
    # First fill: open long (qty=1). Then reversal split: sell-close 1,
    # then sell-open 1.
    assert strategy.fills == [
        (OrderSide.BUY, 1),
        (OrderSide.SELL, 1),
        (OrderSide.SELL, 1),
    ]


def test_indicator_rejects_undeclared_timeframe() -> None:
    """A strategy that asks for an indicator on a timeframe outside its
    declared `timeframes` raises ValueError per the strict multi-TF rule."""

    class _BadStrategy(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M1,)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            ctx.indicator("sma", period=2, timeframe=Timeframe.M5)

    engine = BacktestEngine()
    with pytest.raises(ValueError, match="not declared"):
        engine.run_with_bars(_BadStrategy(), bars=_bars(180), symbol_info=_info())
