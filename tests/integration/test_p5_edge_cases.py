"""Edge-case robustness for Phase 5.

Five scenarios where the surface has to either succeed gracefully or
fail with a clean error — never crash:

1. Strategy that never trades → empty trade list, no exception.
2. Strategy that trades on every bar → high trade count, no exception.
3. Backtest over a 1-bar range → no exception.
4. Backtest against a non-existent symbol → clear ``SymbolNotFoundError``.
5. ReplayController loaded with an empty event-log result → no crash.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tickforge.backtest.engine import BacktestEngine, BacktestResult
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.exceptions import SymbolNotFoundError
from tickforge.gui.app import bootstrap
from tickforge.gui.replay.controller import ReplayController
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    bootstrap()
    app = QApplication.instance() or QApplication([])
    yield app


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, tzinfo=UTC) + timedelta(seconds=s)


def _bars(n: int) -> list[Bar]:
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0 + i * 0.01,
            high=100.25 + i * 0.01,
            low=99.75 + i * 0.01,
            close=100.0 + i * 0.01,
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


# ─── 1. never-trade strategy ───────────────────────────────────────────


class _NeverTrades(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def test_strategy_that_never_trades_produces_empty_trade_list() -> None:
    res = BacktestEngine().run_with_bars(_NeverTrades(), bars=_bars(3600), symbol_info=_info())
    assert res.trades == []
    assert res.final_cash == 100_000.0
    # Equity stays flat at initial cash for every snapshot.
    assert all(v == 100_000.0 for v in res.equity_curve["equity"].to_list())


# ─── 2. always-trade strategy ──────────────────────────────────────────


class _AlternatingTrades(Strategy):
    """On every M1 close, flip the position — buys, sells, buys, …
    Generates a steady trickle of fills + trades (one round-trip every
    second M1 close)."""

    version = "0.1.0"

    def on_start(self, ctx: StrategyContext) -> None:
        self._next_long = True

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if self._next_long:
            ctx.buy(qty=1)
        else:
            ctx.sell(qty=1)
        self._next_long = not self._next_long


def test_strategy_that_trades_every_bar_runs_to_completion() -> None:
    """120 M1 closes → ~120 fills, ~60 round-trip trades. Just check
    we ran to the end without exceptions and produced a believable
    trade count."""
    bars = _bars(7200)  # 2 hours → 120 M1 closes
    res = BacktestEngine().run_with_bars(_AlternatingTrades(), bars=bars, symbol_info=_info())
    assert isinstance(res, BacktestResult)
    assert len(res.trades) >= 30, (
        f"expected ≥ 30 round-trip trades for alternating strategy, got {len(res.trades)}"
    )


# ─── 3. 1-bar backtest ─────────────────────────────────────────────────


def test_one_bar_backtest_is_graceful() -> None:
    res = BacktestEngine().run_with_bars(_NeverTrades(), bars=_bars(1), symbol_info=_info())
    # One equity sample, zero trades.
    assert res.equity_curve.height == 1
    assert res.trades == []


def test_zero_bars_backtest_is_graceful() -> None:
    res = BacktestEngine().run_with_bars(_NeverTrades(), bars=[], symbol_info=_info())
    assert res.equity_curve.height == 0
    assert res.trades == []
    # Strategy never started — on_start should not have fired and
    # therefore on_stop should not either. We don't have a flag to
    # check that here; what we DO check is no crash + clean result.


# ─── 4. non-existent symbol via repository ─────────────────────────────


async def _try_fetch_unknown_symbol() -> None:
    """Probe the repo with a symbol that's not in `symbols` table.
    The repo raises ``SymbolNotFoundError`` with an actionable message
    (per `tickforge.exceptions`)."""
    from tickforge.data.storage.repository import BarRepository  # noqa: PLC0415

    async with BarRepository.from_settings() as repo:
        await repo.symbol_info("__definitely_not_a_real_symbol__")


@pytest.mark.asyncio
async def test_unknown_symbol_raises_clean_error() -> None:
    """The GUI's `_on_run_requested` path catches this and surfaces
    `RunState.FAILED` — here we check the underlying repo contract."""
    with pytest.raises(SymbolNotFoundError) as exc_info:
        await _try_fetch_unknown_symbol()
    # The exception message must mention the symbol so the failure
    # banner is actionable.
    assert "__definitely_not_a_real_symbol__" in str(exc_info.value)


# ─── 5. empty / minimal replay ─────────────────────────────────────────


def test_replay_controller_on_empty_result_does_not_crash(qapp: QApplication) -> None:
    """Zero-bar BacktestResult fed to ReplayController → all controls
    are no-ops, no exception."""
    res = BacktestEngine().run_with_bars(_NeverTrades(), bars=[], symbol_info=_info())
    ctrl = ReplayController()
    ctrl.load(result=res, bars=[])

    # Every transition must be a clean no-op on empty replay.
    ctrl.play()
    ctrl.pause()
    ctrl.stop()
    ctrl.step_forward()
    ctrl.seek(10)
    ctrl.seek(-10)

    assert ctrl.total_bars == 0
    assert ctrl.current_idx == 0
    assert ctrl.is_playing is False


def test_replay_controller_on_single_bar_replay(qapp: QApplication) -> None:
    """Single-bar load: seek + step boundaries don't go negative or
    past end."""
    res = BacktestEngine().run_with_bars(_NeverTrades(), bars=_bars(1), symbol_info=_info())
    ctrl = ReplayController()
    ctrl.load(result=res, bars=_bars(1))

    assert ctrl.total_bars == 1
    ctrl.step_forward()  # cap at 0 since len-1 = 0
    assert ctrl.current_idx == 0
    ctrl.seek(999)
    assert ctrl.current_idx == 0
