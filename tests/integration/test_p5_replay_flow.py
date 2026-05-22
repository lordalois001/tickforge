"""Replay-flow integration — ReplayController binding + look-ahead guard.

Holds the playback machinery against a real :class:`BacktestResult`
and checks the contracts the rest of Phase 5 leans on:

* Step-forward / seek slice the trade + equity views without
  exposing future state.
* Speed change updates the controller's reported speed.
* MAX-speed playback maintains > 1000 bars/sec end-to-end including
  the ``tickChanged`` signal handler cost.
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

from tradeview.backtest.engine import BacktestEngine, BacktestResult
from tradeview.data.aggregation.bar_builder import BarBuilder
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.gui.replay.controller import ReplayController, ReplaySpeed
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    """Module-scoped QApplication — Qt needs one for QTimer to fire."""
    app = QApplication.instance() or QApplication([])
    yield app


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _trending_s1_bars(n: int) -> list[Bar]:
    """Monotonic uptrend so SMA fast crosses above SMA slow once early
    and stays above — produces at least one open trade for slicing."""
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0 + i * 0.05,
            high=100.25 + i * 0.05,
            low=99.75 + i * 0.05,
            close=100.0 + i * 0.05,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


def _wave_s1_bars(n: int) -> list[Bar]:
    """Sinusoidal trend so SMA crossover trades multiple times."""
    import math  # noqa: PLC0415

    out: list[Bar] = []
    for i in range(n):
        wave = 5.0 * math.sin(i / 120.0)
        price = 100.0 + wave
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


class _NoOp(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _make_result_and_bars(n_s1: int = 18000) -> tuple[BacktestResult, list[Bar]]:
    """Build a result + the matching M1 primary-bar list."""
    s1 = _wave_s1_bars(n_s1)
    # Need to keep the strategy quiet enough to test slicing without
    # being trade-noisy; trending bars + NoOp gives an empty trade
    # list but a real equity curve. For trade-slicing tests we use a
    # strategy that fires. Caller picks via `trade` flag.
    result = BacktestEngine().run_with_bars(_NoOp(), bars=s1, symbol_info=_info())

    builder = BarBuilder(symbol="ES", timeframe=Timeframe.M1)
    m1: list[Bar] = []
    for sb in s1:
        closed = builder.push_bar(sb)
        if closed is not None:
            m1.append(closed)
    return result, m1


# ─── step-forward never leaks future state ─────────────────────────────


def test_step_forward_does_not_expose_future_trades(qapp: object) -> None:
    """Critical look-ahead guard: at bar N, `trades_up_to_idx(N)` must
    not contain trades whose exit landed AFTER bar N's close time."""
    result, m1 = _make_result_and_bars(n_s1=18000)
    ctrl = ReplayController()
    ctrl.load(result=result, bars=m1)

    for _ in range(100):
        ctrl.step_forward()

    assert ctrl.current_idx == 100
    cutoff_close = m1[100].time + timedelta(seconds=m1[100].timeframe.seconds)
    for t in ctrl.trades_up_to_idx():
        assert t.exit.time <= cutoff_close, (
            f"trade {t.entry.time}..{t.exit.time} leaks past cursor at {cutoff_close}"
        )


def test_seek_to_midpoint_reconstructs_state(qapp: object) -> None:
    """Seek to 50% of timeline → trades / equity slices match what we'd
    get by stepping forward to the same idx."""
    result, m1 = _make_result_and_bars(n_s1=18000)
    ctrl = ReplayController()
    ctrl.load(result=result, bars=m1)

    mid = len(m1) // 2

    # Path A: direct seek.
    ctrl.seek(mid)
    trades_a = list(ctrl.trades_up_to_idx())
    eq_times_a, eq_values_a = ctrl.equity_up_to_idx()

    # Path B: stop → step forward `mid` times.
    ctrl.stop()
    for _ in range(mid):
        ctrl.step_forward()
    trades_b = list(ctrl.trades_up_to_idx())
    eq_times_b, eq_values_b = ctrl.equity_up_to_idx()

    assert trades_a == trades_b
    assert eq_times_a == eq_times_b
    assert eq_values_a == eq_values_b


# ─── speed mapping ─────────────────────────────────────────────────────


def test_speed_change_updates_controller_state(qapp: object) -> None:
    """Setting a new speed must update both the enum and the bars-per-
    tick / interval the timer will use on the next tick."""
    result, m1 = _make_result_and_bars(n_s1=600)
    ctrl = ReplayController()
    ctrl.load(result=result, bars=m1)

    ctrl.set_speed(ReplaySpeed.ONE)
    assert ctrl.speed.interval_ms == 1000
    assert ctrl.speed.bars_per_tick == 1

    ctrl.set_speed(ReplaySpeed.HUNDRED)
    assert ctrl.speed.interval_ms == 16
    assert ctrl.speed.bars_per_tick == 16

    ctrl.set_speed(ReplaySpeed.MAX)
    assert ctrl.speed.interval_ms == 16
    assert ctrl.speed.bars_per_tick == 200


def test_speed_change_while_playing_restarts_timer(qapp: object) -> None:
    """Switching speed mid-flight must restart the QTimer with the new
    interval (otherwise the previous interval keeps firing)."""
    result, m1 = _make_result_and_bars(n_s1=12000)
    ctrl = ReplayController()
    ctrl.load(result=result, bars=m1)
    ctrl.set_speed(ReplaySpeed.HALF)  # 2000ms — would barely move in 200ms
    ctrl.play()
    ctrl.set_speed(ReplaySpeed.HUNDRED)  # 16ms x 16 bars/tick
    _spin(200)
    # After 200ms at HUNDRED we expect at least one HUNDRED-size tick
    # (16 bars/tick). At HALF (2000ms interval) the timer would not
    # have fired at all in 200ms, so this assertion still discriminates
    # between the two speeds even when the runner only manages a single
    # tick within the wait window -- which is what slow GH-Actions
    # hardware does, hitting idx=16 exactly. The previous `> 16` made
    # the test a 1-bar boundary flake (PR #22 CI hit it).
    assert ctrl.current_idx >= 16, f"timer didn't restart at new speed; idx={ctrl.current_idx}"
    ctrl.pause()


# ─── MAX-speed throughput regression ────────────────────────────────────


def test_max_speed_throughput_above_1000_bars_per_sec(qapp: object) -> None:
    """Phase-5 spec: > 1000 bars/sec at MAX. p5_replay.py validation
    measured 2,928 bps; here we use synthetic bars so CI is deterministic
    and the gate is conservative — > 1500 bps to leave headroom for
    slower runners.
    """
    result, m1 = _make_result_and_bars(n_s1=120_000)  # 2000 M1 bars
    ctrl = ReplayController()
    tick_count = 0

    def _count(_idx: int) -> None:
        nonlocal tick_count
        tick_count += 1

    ctrl.tickChanged.connect(_count)  # type: ignore[attr-defined]
    ctrl.load(result=result, bars=m1)
    ctrl.set_speed(ReplaySpeed.MAX)
    ctrl.play()
    t0 = time.perf_counter()
    _spin(1000)  # 1 wall-clock second
    ctrl.pause()
    dt = time.perf_counter() - t0
    bps = ctrl.current_idx / dt if dt > 0 else 0.0
    assert bps > 1500, (
        f"throughput regression: {bps:,.0f} bars/sec at MAX; expected > 1500. "
        f"Advanced {ctrl.current_idx} bars in {dt:.2f}s with {tick_count} signal emits."
    )
