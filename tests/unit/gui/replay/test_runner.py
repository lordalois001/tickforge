"""BacktestRunner — threaded engine wrapper.

Asserts the public contract:

* ``progressChanged`` emits monotonically non-decreasing percent values
  up to and including 100.
* ``runFinished`` emits a real :class:`BacktestResult` whose contents
  match running the engine directly on the same inputs.
* ``runFailed`` translates a strategy-side exception into a string
  signal instead of propagating up the thread.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtCore import QEventLoop, Qt, QTimer

from tradeview.backtest.engine import BacktestEngine, BacktestResult
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.gui.replay.runner import BacktestRunner, RunConfig
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _bars(n: int) -> list[Bar]:
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0 + i * 0.1,
            high=100.25 + i * 0.1,
            low=99.75 + i * 0.1,
            close=100.0 + i * 0.1,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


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


class _Boom(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        raise RuntimeError("strategy blew up")


def _config(strategy: Strategy, n_bars: int = 600) -> RunConfig:
    bars = _bars(n_bars)
    return RunConfig(
        strategy=strategy,
        bars=bars,
        symbol_info=_info(),
        primary_timeframe=Timeframe.M1,
        start=bars[0].time,
        end=bars[-1].time,
    )


def _wait_for(signal: object, *, timeout_ms: int = 5000) -> None:
    """Spin a local event loop until `signal` fires or the timeout hits."""
    loop = QEventLoop()
    signal.connect(loop.quit)  # type: ignore[attr-defined]
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()


def test_runner_emits_progress_and_finished(qapp: object) -> None:
    runner = BacktestRunner(_config(_NoOp(), n_bars=600))

    progress_values: list[int] = []
    finished_payload: list[BacktestResult] = []
    runner.progressChanged.connect(  # type: ignore[attr-defined]
        progress_values.append, Qt.ConnectionType.QueuedConnection
    )
    runner.runFinished.connect(  # type: ignore[attr-defined]
        finished_payload.append, Qt.ConnectionType.QueuedConnection
    )

    runner.start()
    _wait_for(runner.runFinished)
    # Make sure the worker thread is fully done before we inspect state.
    assert runner.wait(2000)

    assert progress_values, "expected at least one progressChanged emit"
    # Monotonically non-decreasing.
    assert progress_values == sorted(progress_values)
    assert progress_values[-1] == 100
    assert all(0 <= p <= 100 for p in progress_values)

    assert len(finished_payload) == 1
    result = finished_payload[0]
    assert isinstance(result, BacktestResult)
    # Equity-curve has one row per 1s bar.
    assert result.equity_curve.height == 600
    assert runner.result is result


def test_runner_result_matches_direct_engine_invocation(qapp: object) -> None:
    cfg = _config(_NoOp(), n_bars=300)
    runner = BacktestRunner(cfg)
    runner.start()
    _wait_for(runner.runFinished)
    assert runner.wait(2000)

    reference = BacktestEngine().run_with_bars(
        strategy=_NoOp(),
        bars=cfg.bars,
        symbol_info=cfg.symbol_info,
    )

    assert runner.result is not None
    assert runner.result.equity_curve.height == reference.equity_curve.height
    assert runner.result.final_cash == reference.final_cash
    assert len(runner.result.trades) == len(reference.trades)


def test_runner_translates_strategy_exception_into_signal(qapp: object) -> None:
    runner = BacktestRunner(_config(_Boom(), n_bars=120))

    failed_payload: list[str] = []
    finished_payload: list[BacktestResult] = []
    runner.runFailed.connect(  # type: ignore[attr-defined]
        failed_payload.append, Qt.ConnectionType.QueuedConnection
    )
    runner.runFinished.connect(  # type: ignore[attr-defined]
        finished_payload.append, Qt.ConnectionType.QueuedConnection
    )

    runner.start()
    _wait_for(runner.runFailed)
    assert runner.wait(2000)

    assert len(failed_payload) == 1
    assert "blew up" in failed_payload[0]
    assert finished_payload == []
    assert runner.result is None


def test_runner_empty_bars_still_emits_100_percent(qapp: object) -> None:
    cfg = RunConfig(
        strategy=_NoOp(),
        bars=[],
        symbol_info=_info(),
        primary_timeframe=Timeframe.M1,
        start=_t(0),
        end=_t(0),
    )
    runner = BacktestRunner(cfg)

    progress_values: list[int] = []
    runner.progressChanged.connect(  # type: ignore[attr-defined]
        progress_values.append, Qt.ConnectionType.QueuedConnection
    )

    runner.start()
    _wait_for(runner.runFinished)
    assert runner.wait(2000)

    # Forced final 100 even with no bars.
    assert progress_values == [100]


if __name__ == "__main__":
    pytest.main([__file__])
