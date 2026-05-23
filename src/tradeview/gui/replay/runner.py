"""Threaded wrapper around :class:`BacktestEngine.run_with_bars`.

The Strategy-Tester tab needs to run a backtest synchronously from the
user's perspective (the Run-button blocks until the result comes back),
but the Qt event loop must stay responsive so the progress dialog can
repaint and the user can cancel. A `QThread` strikes the right balance:
the engine itself stays the pure, sync function it already is; only the
GUI plumbing knows that work happens off-thread.

The engine's `progress_callback` fires from the worker thread. We
forward it as Qt signals (``progressChanged(percent: int)`` for legacy
listeners and ``progressDetail(processed, total, eta_seconds)`` for
the ETA-aware status line). Cross-thread emit uses queued connections
by default, so receivers in the GUI thread see safe slot invocations.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QThread, Signal

from tradeview.backtest.commission import CommissionModel
from tradeview.backtest.engine import BacktestEngine, BacktestResult
from tradeview.backtest.slippage import SlippageModel
from tradeview.data.types import Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy

__all__ = ["BacktestRunner", "RunConfig"]


@dataclass(frozen=True, slots=True)
class RunConfig:
    """Everything the runner needs to invoke the engine.

    Bars + symbol_info are pre-fetched by the GUI before the runner
    starts — we don't want async DB calls inside the worker thread when
    the engine itself is pure-sync given the inputs.
    """

    strategy: Strategy
    bars: Sequence[Bar]
    symbol_info: SymbolInfo
    primary_timeframe: Timeframe
    start: datetime
    end: datetime
    initial_cash: float = 100_000.0
    slippage: SlippageModel | None = None
    commission: CommissionModel | None = None
    close_open_positions_at_end: bool = False


class BacktestRunner(QThread):
    """Run a backtest off the GUI thread.

    Signals
    -------
    ``progressChanged(int)``
        Emitted with a 0..100 integer as the engine processes bars.
        Fires roughly once per percent; the engine guarantees one final
        100% emit before the run finishes.
    ``runFinished(object)``
        Emitted with the :class:`BacktestResult` once the run completes.
        Connected via ``Qt.ConnectionType.QueuedConnection`` semantics
        because the signal crosses threads.
    ``runFailed(str)``
        Emitted with a string repr of any uncaught exception. The
        worker swallows the exception so the thread terminates cleanly;
        the GUI is expected to surface the message.
    """

    progressChanged = Signal(int)  # noqa: N815 — Qt signal convention
    # processed, total, eta_seconds (-1 if not enough samples yet)
    progressDetail = Signal(int, int, float)  # noqa: N815
    runFinished = Signal(object)  # noqa: N815
    runFailed = Signal(str)  # noqa: N815

    def __init__(self, config: RunConfig, parent: object | None = None) -> None:
        # `parent` typed as object to avoid pulling QObject into the
        # call sites; QThread accepts None.
        super().__init__(parent)  # type: ignore[arg-type]
        self._config = config
        self._result: BacktestResult | None = None

    @property
    def result(self) -> BacktestResult | None:
        """The completed result, available after `runFinished` has fired.
        ``None`` while running or on failure."""
        return self._result

    def run(self) -> None:
        cfg = self._config
        last_percent = -1
        run_start = time.monotonic()

        def _on_progress(current: int, total: int) -> None:
            nonlocal last_percent
            percent = (100 * current) // total if total else 100
            if percent != last_percent:
                last_percent = percent
                self.progressChanged.emit(percent)
                # ETA: extrapolate elapsed wall-clock over remaining work.
                # Below the first percent we don't have enough signal, so
                # emit -1 to let the receiver render "ETA --".
                elapsed = time.monotonic() - run_start
                eta = elapsed * (total - current) / current if current > 0 and total > 0 else -1.0
                self.progressDetail.emit(current, total, eta)

        engine = BacktestEngine()
        try:
            result = engine.run_with_bars(
                strategy=cfg.strategy,
                bars=cfg.bars,
                symbol_info=cfg.symbol_info,
                initial_cash=cfg.initial_cash,
                slippage=cfg.slippage,
                commission=cfg.commission,
                close_open_positions_at_end=cfg.close_open_positions_at_end,
                progress_callback=_on_progress,
            )
        except Exception as exc:
            self.runFailed.emit(f"{type(exc).__name__}: {exc}")
            return

        self._result = result
        # Belt-and-suspenders: the engine guarantees a final 100% but
        # if the bar list was empty (warm-up never completed) we'd be
        # stuck at the last emitted percent, so force a final tick.
        if last_percent != 100:
            self.progressChanged.emit(100)
        self.runFinished.emit(result)
