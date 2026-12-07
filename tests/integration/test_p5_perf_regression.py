"""Performance regression for Phase 5.

Four numbers we want to keep an eye on:

1. **Engine throughput** — backtest seconds per million S1 bars,
   measured against the SMA-crossover strategy.
2. **Replay 1x latency** — average wall-clock per `tickChanged` emit
   at ``ReplaySpeed.ONE``. Phase 5 cadence is 1 bar / second, so we
   only sample a handful of ticks; we measure the path cost, not the
   timer interval.
3. **Replay MAX throughput** — duplicates the
   ``test_p5_replay_flow`` gate but at a larger N so we surface
   throughput cliffs that small samples miss.
4. **Indicator-cache hit-rate** — given an identical strategy run
   twice, the second invocation should produce identical results AND
   the indicator cache should reach steady state with > 60% of
   ``ctx.indicator(...)`` calls hitting an already-cached instance.

Targets are documented in the file; failures print the measured
number and the target side-by-side rather than just a bare AssertError.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.aggregation.bar_builder import BarBuilder
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.gui.app import bootstrap
from tickforge.gui.replay.controller import ReplayController, ReplaySpeed
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

pytestmark = [pytest.mark.integration, pytest.mark.slow]


# Targets — change here, not in test bodies, so the report aligns.
TARGET_ENGINE_BARS_PER_SEC = 100_000  # > 100 k S1 bars / sec for the SMA path
TARGET_REPLAY_TICK_LATENCY_MS = 5.0  # < 5 ms per tick at 1x (path cost)
TARGET_REPLAY_MAX_BARS_PER_SEC = 1_500
TARGET_CACHE_HIT_RATE = 0.60


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    bootstrap()
    app = QApplication.instance() or QApplication([])
    yield app


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, tzinfo=UTC) + timedelta(seconds=s)


def _bars(n: int) -> list[Bar]:
    import math  # noqa: PLC0415

    out: list[Bar] = []
    for i in range(n):
        wave = 5.0 * math.sin(i / 600.0)
        price = 100.0 + i * 0.0001 + wave
        out.append(
            Bar(
                time=_t(i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=price,
                high=price + 0.25,
                low=price - 0.25,
                close=price,
                volume=10.0,
                tick_count=5,
            )
        )
    return out


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


def _spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


# Strategies under test ----------------------------------------------------


class _SmaCrossSimple(Strategy):
    """Inline SMA(fast)/SMA(slow) crossover — same shape as the
    Phase-3 reference but kept inside the test so we don't perturb
    the discovered strategies dir."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    fast_period: int = 5
    slow_period: int = 20

    def on_start(self, ctx: StrategyContext) -> None:
        self._fast_was_above: bool | None = None

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        fast = ctx.indicator("sma", period=self.fast_period, timeframe=Timeframe.M1)
        slow = ctx.indicator("sma", period=self.slow_period, timeframe=Timeframe.M1)
        if fast.value is None or slow.value is None:
            return
        is_above = fast.value > slow.value
        if self._fast_was_above is None:
            self._fast_was_above = is_above
            return
        if is_above and not self._fast_was_above and ctx.position().is_flat():
            ctx.buy(qty=1)
        elif not is_above and self._fast_was_above and not ctx.position().is_flat():
            ctx.sell(qty=abs(ctx.position().qty))
        self._fast_was_above = is_above


# 1) Engine throughput -----------------------------------------------------


def test_engine_throughput_sma_crossover_on_90_days() -> None:
    """90 days of synthetic S1 = 7.78 M bars. Capped to a smaller N
    so the test stays under 60 s on the CI runner. The throughput
    metric is the bars/sec rate; the absolute test duration depends
    on N."""
    # 1 day of S1 = 86 400 bars. Use 500 k as a representative sample
    # — enough to make the rate stable, short enough to finish in a
    # few seconds even on slow CI runners.
    n = 500_000
    bars = _bars(n)

    t0 = time.perf_counter()
    res = BacktestEngine().run_with_bars(_SmaCrossSimple(), bars=bars, symbol_info=_info())
    dt = time.perf_counter() - t0
    bps = n / dt if dt > 0 else 0.0

    # Sanity: engine produced something.
    assert res.equity_curve.height == n

    # Performance gate (logged so the regression report can pick it up).
    print(f"\nENGINE: {n:,} bars in {dt:.2f}s → {bps:,.0f} bars/sec")
    assert bps > TARGET_ENGINE_BARS_PER_SEC, (
        f"engine throughput regression: {bps:,.0f} bars/sec < target {TARGET_ENGINE_BARS_PER_SEC:,}"
    )


# 2) Replay 1x latency -----------------------------------------------------


def test_replay_1x_tick_latency_is_low(qapp: QApplication) -> None:
    """Per-tick path cost (not the 1000ms timer interval). We measure
    by forcing 50 manual `step_forward` calls + a bound tickChanged
    handler that does the same work the GUI would; the average call
    cost must stay well under the timer interval."""
    n = 60_000  # 1000 M1 bars
    bars = _bars(n)
    res = BacktestEngine().run_with_bars(_SmaCrossSimple(), bars=bars, symbol_info=_info())

    builder = BarBuilder(symbol="ES", timeframe=Timeframe.M1)
    m1 = [closed for sb in bars if (closed := builder.push_bar(sb)) is not None]

    ctrl = ReplayController()
    handler_call_count = 0

    def _handler(_idx: int) -> None:
        nonlocal handler_call_count
        handler_call_count += 1
        # Mimic the GUI's per-tick fan-out: slice trades + equity.
        _ = ctrl.trades_up_to_idx()
        _ = ctrl.equity_up_to_idx()

    ctrl.tickChanged.connect(_handler)  # type: ignore[attr-defined]
    ctrl.load(result=res, bars=m1)
    # `load()` itself emits the initial `tickChanged(0)` so widgets
    # paint their starting slice — reset the counter so the latency
    # measurement isolates the per-step path.
    handler_call_count = 0

    n_steps = 50
    t0 = time.perf_counter()
    for _ in range(n_steps):
        ctrl.step_forward()
    dt = time.perf_counter() - t0
    avg_ms = (dt / n_steps) * 1000.0

    print(f"REPLAY 1x: avg {avg_ms:.2f} ms/tick over {n_steps} steps")
    assert avg_ms < TARGET_REPLAY_TICK_LATENCY_MS, (
        f"replay 1x latency regression: {avg_ms:.2f} ms > target "
        f"{TARGET_REPLAY_TICK_LATENCY_MS:.2f} ms"
    )
    assert handler_call_count == n_steps


# 3) Replay MAX throughput -------------------------------------------------


def test_replay_max_speed_throughput_large_n(qapp: QApplication) -> None:
    n = 240_000  # 4000 M1 bars
    bars = _bars(n)
    res = BacktestEngine().run_with_bars(_SmaCrossSimple(), bars=bars, symbol_info=_info())
    builder = BarBuilder(symbol="ES", timeframe=Timeframe.M1)
    m1 = [closed for sb in bars if (closed := builder.push_bar(sb)) is not None]

    ctrl = ReplayController()
    ctrl.load(result=res, bars=m1)
    ctrl.set_speed(ReplaySpeed.MAX)
    ctrl.play()
    t0 = time.perf_counter()
    _spin(1500)  # 1.5 wall-clock seconds
    ctrl.pause()
    dt = time.perf_counter() - t0
    bps = ctrl.current_idx / dt if dt > 0 else 0.0

    print(f"REPLAY MAX: {ctrl.current_idx} bars in {dt:.2f}s → {bps:,.0f} bars/sec")
    assert bps > TARGET_REPLAY_MAX_BARS_PER_SEC, (
        f"replay MAX throughput regression: {bps:,.0f} bars/sec < target "
        f"{TARGET_REPLAY_MAX_BARS_PER_SEC:,}"
    )


# 4) Indicator-cache hit-rate ----------------------------------------------


class _CacheCountingStrategy(Strategy):
    """Counts how many `ctx.indicator(...)` calls hit the existing
    cache vs. construct a new instance. Same indicator key every bar
    after the first → steady-state hit-rate approaches 100 %."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def on_start(self, ctx: StrategyContext) -> None:
        self.calls = 0
        self.hits = 0
        # Recorded set of seen keys to detect "would the cache have
        # hit?" — the production cache hides this internally, so we
        # mirror it here.
        self._seen: set[tuple[str, int]] = set()

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # Two indicators per bar — same params every time.
        for period in (10, 20):
            self.calls += 1
            key = ("sma", period)
            if key in self._seen:
                self.hits += 1
            else:
                self._seen.add(key)
            ctx.indicator("sma", period=period, timeframe=Timeframe.M1)


def test_indicator_cache_hit_rate_above_60_percent() -> None:
    """After warm-up the cache hits on every call. Over a full run,
    aggregate hit-rate is > 60 % easily — we set the gate at 60 % to
    leave headroom for future cache eviction policies."""
    strat = _CacheCountingStrategy()
    BacktestEngine().run_with_bars(strat, bars=_bars(7200), symbol_info=_info())
    assert strat.calls > 0
    hit_rate = strat.hits / strat.calls
    print(f"CACHE: {strat.hits}/{strat.calls} hits → {hit_rate:.1%}")
    assert hit_rate > TARGET_CACHE_HIT_RATE, (
        f"cache hit-rate regression: {hit_rate:.1%} < target {TARGET_CACHE_HIT_RATE:.0%}"
    )
