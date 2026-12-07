"""Phase-3 end-to-end equivalence test (P3-13).

Reproduces the Phase-2 V-B SMA-crossover trade sequence using the new
`ctx.indicator("sma", period=...)` API and asserts byte-identical fills
and trades versus the manual-rolling-sum strategy.

This is the structural proof that the Phase-3 indicator framework is a
drop-in replacement for the hand-rolled computation used in V-B: same
bars in, same trades out. Off-by-one or initialisation bugs in the
batch-vs-incremental boundary (the place where Phase-2 was hardened)
show up here as a divergence in either the fills timeline or the trade
P&L.

Uses a synthetic deterministic bar sequence — no DB, no Dukascopy
download. The sequence is constructed to produce multiple golden and
death crosses so we exercise both directions of the strategy.
"""

from __future__ import annotations

import importlib.util
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

SYMBOL = "TEST"
FAST = 20
SLOW = 50


# ─── Synthetic bar sequence ────────────────────────────────────────────────


def _make_s1_bars() -> list[Bar]:
    """Build ~120 minutes of 1s bars whose M5 closes trace a sinusoid.

    A sine has predictable crossings of its moving averages, so we get a
    handful of well-defined golden and death crosses without needing a
    real price series.
    """
    start = datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC)
    bars: list[Bar] = []
    # 120 minutes * 60s = 7200 s1 bars → about 24 M5 closes; sine with
    # period of ~3 M5 buckets won't trigger SMA(50) crossings, so we use
    # a slower drift superimposed with a faster oscillation.
    # Target: enough M5 bars (≥120) for SMA(50) to be defined AND cross
    # at least twice. 600 min = 10 h → 7200 M5 closes? No, 120 M5 closes
    # over 600 minutes. Good.
    n_seconds = 600 * 60  # 600 minutes → 120 M5 closes
    for i in range(n_seconds):
        # Slow drift + small fast wiggle. Amplitudes tuned by hand so
        # SMA(20) crosses SMA(50) multiple times over the run.
        t = i / 60.0  # minutes
        price = 100.0 + 5.0 * math.sin(t / 40.0) + 1.0 * math.sin(t / 4.0)
        bars.append(
            Bar(
                time=start + timedelta(seconds=i),
                symbol=SYMBOL,
                timeframe=Timeframe.S1,
                open=price,
                high=price + 0.25,
                low=price - 0.25,
                close=price,
                volume=10.0,
                tick_count=5,
            )
        )
    return bars


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol=SYMBOL,
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


# ─── Reference: Phase-2 manual SMA strategy ────────────────────────────────


class _ManualSmaCrossover(Strategy):
    """Verbatim port of the V-B `SmaCrossover` to the Phase-3 ABC.

    Computes SMAs by summing `ctx.history(M5, n=SLOW)["close"]` — the
    same arithmetic Phase 2 used, now packaged in the new lifecycle.
    """

    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.prev_diff: float | None = None

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        h = ctx.history(Timeframe.M5, n=SLOW)
        if h.height < SLOW:
            return
        closes = h["close"].to_list()
        fast = sum(closes[-FAST:]) / FAST
        slow = sum(closes) / SLOW
        diff = fast - slow

        if self.prev_diff is not None:
            crossed_up = self.prev_diff <= 0 < diff
            crossed_down = self.prev_diff >= 0 > diff
            if crossed_up and ctx.position().is_flat():
                ctx.buy(qty=1)
            elif crossed_down and not ctx.position().is_flat():
                pos = ctx.position()
                ctx.sell(qty=pos.qty)
        self.prev_diff = diff


# ─── Load the indicator-based reference from strategies/ ───────────────────


def _load_indicator_strategy() -> type[Strategy]:
    """Import the underscore-prefixed file from strategies/ by path.

    We don't rely on `Registry` here because the registry intentionally
    skips `_*.py` files; this test wants the class anyway.
    """
    repo_root = Path(__file__).resolve().parents[3]
    path = repo_root / "strategies" / "_test_sma_crossover.py"
    spec = importlib.util.spec_from_file_location("_p3_sma_test_strategy", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(type[Strategy], module.SmaCrossoverIndicatorBased)


# ─── Equivalence test ──────────────────────────────────────────────────────


def test_indicator_based_sma_crossover_matches_manual_v_b() -> None:
    bars = _make_s1_bars()
    info = _info()
    engine = BacktestEngine()

    manual = _ManualSmaCrossover()
    res_manual = engine.run_with_bars(manual, bars=bars, symbol_info=info)

    indicator_cls = _load_indicator_strategy()
    indicator_based = indicator_cls()
    res_indicator = engine.run_with_bars(indicator_based, bars=bars, symbol_info=info)

    # Sanity: the synthetic sequence must actually produce trades, else
    # this test would be vacuously green.
    assert len(res_manual.trades) > 0, "synthetic sequence produced no trades"

    # Fill timelines: same count, same times, same prices, same sides.
    fills_manual = [e for e in res_manual.event_log if e.type.value == "order_filled"]
    fills_indicator = [e for e in res_indicator.event_log if e.type.value == "order_filled"]
    assert len(fills_manual) == len(fills_indicator)
    for fm, fi in zip(fills_manual, fills_indicator, strict=True):
        assert fm.time == fi.time
        assert fm.data["side"] == fi.data["side"]
        assert fm.data["qty"] == fi.data["qty"]
        assert math.isclose(fm.data["price"], fi.data["price"], rel_tol=1e-12, abs_tol=1e-12)

    # Trades: same realised P&L sequence to within float tolerance.
    assert len(res_manual.trades) == len(res_indicator.trades)
    for tm, ti in zip(res_manual.trades, res_indicator.trades, strict=True):
        assert tm.entry.time == ti.entry.time
        assert tm.exit.time == ti.exit.time
        assert math.isclose(tm.gross_pnl, ti.gross_pnl, rel_tol=1e-12, abs_tol=1e-9)

    # Final cash equivalence (the ultimate ledger check).
    assert math.isclose(
        res_manual.final_cash, res_indicator.final_cash, rel_tol=1e-12, abs_tol=1e-6
    )
