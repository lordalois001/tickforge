"""Indicator-based SMA-crossover used by the Phase-3 end-to-end test.

Leading underscore = ignored by discovery. This file is the canonical
"can a Phase-3 strategy reproduce the V-B trade sequence using only
`ctx.indicator()` instead of manual rolling sums?" reference. The test
under `tests/integration/test_p3_sma_crossover_equivalence.py` runs this
strategy and a hand-written manual-SMA strategy over the same synthetic
bars and asserts identical fills, identical trades.
"""

from __future__ import annotations

from tickforge.data.types import Bar, Timeframe
from tickforge.optimization.params import IntParam
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext


class SmaCrossoverIndicatorBased(Strategy):
    """Long on golden cross (fast crosses above slow), flat on death cross.

    Same trading logic as the Phase-2 V-B SmaCrossover, but the SMAs come
    from `ctx.indicator("sma", period=N)` instead of being summed from
    `ctx.history()`. Used as the equivalence reference for Phase 3.
    """

    name = "SMA Crossover (indicator-based)"
    version = "0.1.0"
    timeframes = (Timeframe.M5,)
    hidden = True  # leave out of GUI; only the test uses it

    fast_period = IntParam(default=20, low=2, high=200, step=1)
    slow_period = IntParam(default=50, low=2, high=500, step=1)

    def __init__(self) -> None:
        self.prev_diff: float | None = None

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        fast = ctx.indicator("sma", period=self.fast_period).value
        slow = ctx.indicator("sma", period=self.slow_period).value
        if fast is None or slow is None:
            return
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
