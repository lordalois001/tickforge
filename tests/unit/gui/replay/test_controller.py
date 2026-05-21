"""ReplayController — playback state machine.

Tests the public state-transition contract:

* play/pause/stop transitions emit the right signals
* seek + step are O(1) and idempotent at the boundaries
* `current_time` and slice accessors are consistent with `current_idx`
* equity slicing tracks the bar timeline
* speed change while playing restarts the timer at the new interval
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtCore import QEventLoop, QTimer

from tradeview.backtest.engine import BacktestEngine, BacktestResult
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.gui.replay.controller import ReplayController, ReplaySpeed
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _make_bars(n: int, *, tf: Timeframe = Timeframe.S1) -> list[Bar]:
    """N consecutive primary-tf bars at the given timeframe."""
    out = []
    for i in range(n):
        out.append(
            Bar(
                time=_t(i * tf.seconds),
                symbol="ES",
                timeframe=tf,
                open=100.0 + i * 0.1,
                high=100.25 + i * 0.1,
                low=99.75 + i * 0.1,
                close=100.0 + i * 0.1,
                volume=10.0,
                tick_count=5,
            )
        )
    return out


class _NoOp(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _make_result(n_bars: int = 300) -> BacktestResult:
    """Real BacktestResult on a NoOp strategy — no trades but a real
    equity_curve and event_log to exercise the slicing logic."""
    s1_bars = _make_bars(n_bars, tf=Timeframe.S1)
    info = SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )
    return BacktestEngine().run_with_bars(_NoOp(), bars=s1_bars, symbol_info=info)


def _spin(ms: int) -> None:
    """Spin the Qt event loop for ms milliseconds so QTimer fires."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


# ─── basic load + state ─────────────────────────────────────────────────────


def test_initial_state_empty(qapp: object) -> None:
    c = ReplayController()
    assert c.current_idx == 0
    assert c.total_bars == 0
    assert c.is_playing is False
    assert c.speed is ReplaySpeed.ONE


def test_load_emits_loaded_and_tick_zero(qapp: object) -> None:
    c = ReplayController()
    bars = _make_bars(100)
    res = _make_result(100)
    loaded_payload: list[int] = []
    tick_payload: list[int] = []
    c.loaded.connect(loaded_payload.append)  # type: ignore[attr-defined]
    c.tickChanged.connect(tick_payload.append)  # type: ignore[attr-defined]

    c.load(result=res, bars=bars)

    assert loaded_payload == [100]
    assert tick_payload == [0]
    assert c.total_bars == 100
    assert c.current_idx == 0
    assert c.current_time() == bars[0].time


# ─── play / pause / stop ────────────────────────────────────────────────────


def test_play_then_pause_emits_play_state(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(50), bars=_make_bars(50))
    states: list[bool] = []
    c.playStateChanged.connect(states.append)  # type: ignore[attr-defined]
    # Load itself emits an initial False; ignore it.
    states.clear()

    c.set_speed(ReplaySpeed.HUNDRED)  # fast so the test finishes
    c.play()
    assert c.is_playing is True
    _spin(50)
    c.pause()
    assert c.is_playing is False

    assert states[0] is True
    assert states[-1] is False


def test_stop_rewinds_to_zero(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(50), bars=_make_bars(50))
    c.seek(25)
    assert c.current_idx == 25

    c.stop()
    assert c.current_idx == 0
    assert c.is_playing is False


def test_play_after_finish_restarts_from_zero(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(20), bars=_make_bars(20))
    c.seek(19)  # last bar
    finished_payload: list[None] = []
    c.replayFinished.connect(lambda: finished_payload.append(None))  # type: ignore[attr-defined]

    c.play()
    # Restarted from 0, not stuck at 19.
    assert c.current_idx == 0


# ─── seek / step ────────────────────────────────────────────────────────────


def test_seek_clamps_and_emits(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(100), bars=_make_bars(100))
    ticks: list[int] = []
    c.tickChanged.connect(ticks.append)  # type: ignore[attr-defined]
    ticks.clear()

    c.seek(50)
    c.seek(50)  # same — no emit
    c.seek(-100)  # clamp to 0
    c.seek(99999)  # clamp to last

    assert ticks == [50, 0, 99]


def test_step_forward_advances_one_bar(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(20), bars=_make_bars(20))
    c.step_forward()
    c.step_forward()
    c.step_forward()
    assert c.current_idx == 3


def test_step_forward_stops_at_end_and_fires_finished_once(
    qapp: object,
) -> None:
    c = ReplayController()
    c.load(result=_make_result(5), bars=_make_bars(5))
    finished: list[None] = []
    c.replayFinished.connect(lambda: finished.append(None))  # type: ignore[attr-defined]

    for _ in range(20):  # over-step on purpose
        c.step_forward()

    assert c.current_idx == 4  # n_bars - 1
    # Finished fires exactly once at the boundary, not on every extra step.
    assert len(finished) == 1


def test_step_forward_is_no_op_during_playback(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(50), bars=_make_bars(50))
    c.set_speed(ReplaySpeed.HUNDRED)
    c.play()
    before = c.current_idx
    c.step_forward()
    # Step is ignored during playback (timer is in charge).
    assert c.current_idx == before
    c.pause()


# ─── seek equivalence: state is a pure function of (load, current_idx) ──────


def test_state_is_pure_function_of_idx(qapp: object) -> None:
    """Seek-to-T and play-to-T must produce identical state.

    Since the controller derives all slice views (trades, equity, time)
    directly from ``current_idx``, this should hold trivially. The test
    is a guard: any future change that adds path-dependent state needs
    to actively break this property to land.
    """
    c = ReplayController()
    c.load(result=_make_result(100), bars=_make_bars(100))

    # Path A: seek directly to 47.
    c.seek(47)
    snap_a = (
        c.current_idx,
        c.current_time(),
        c.trades_up_to_idx(),
        c.equity_up_to_idx(),
    )

    # Path B: stop + step forward 47 times.
    c.stop()
    for _ in range(47):
        c.step_forward()
    snap_b = (
        c.current_idx,
        c.current_time(),
        c.trades_up_to_idx(),
        c.equity_up_to_idx(),
    )

    assert snap_a == snap_b


# ─── speed change ───────────────────────────────────────────────────────────


def test_set_speed_while_playing_restarts_timer(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(200), bars=_make_bars(200))
    c.set_speed(ReplaySpeed.ONE)  # 1000 ms interval
    c.play()
    # Switch to a fast speed.
    c.set_speed(ReplaySpeed.HUNDRED)  # 16 ms interval, 16 bars/tick
    _spin(80)
    # After ~80 ms with 16 ms interval and 16 bars/tick, we should be
    # well past bar 16.
    assert c.current_idx > 16
    c.pause()


def test_set_speed_is_idempotent(qapp: object) -> None:
    c = ReplayController()
    c.load(result=_make_result(20), bars=_make_bars(20))
    c.set_speed(ReplaySpeed.TEN)
    c.set_speed(ReplaySpeed.TEN)
    assert c.speed is ReplaySpeed.TEN


# ─── equity / trades slicing ────────────────────────────────────────────────


def test_equity_up_to_idx_grows_with_position(qapp: object) -> None:
    c = ReplayController()
    bars = _make_bars(60)
    c.load(result=_make_result(60), bars=bars)

    times_0, _ = c.equity_up_to_idx()
    assert len(times_0) >= 1  # at least the bar-0 close

    c.seek(30)
    times_30, _ = c.equity_up_to_idx()
    assert len(times_30) > len(times_0)

    c.seek(59)
    times_59, _ = c.equity_up_to_idx()
    assert len(times_59) >= len(times_30)


def test_trades_up_to_idx_returns_empty_on_noop(qapp: object) -> None:
    # The NoOp strategy never trades.
    c = ReplayController()
    c.load(result=_make_result(60), bars=_make_bars(60))
    c.seek(59)
    assert c.trades_up_to_idx() == []


if __name__ == "__main__":
    pytest.main([__file__])
