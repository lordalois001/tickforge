"""Template for new strategies. Copy and rename.

Files starting with underscore are ignored by the strategy discovery.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from tickforge.data.types import Timeframe
from tickforge.optimization.params import CategoricalParam, FloatParam, IntParam
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tickforge.backtest.types import Fill, Trade
    from tickforge.data.types import Bar, Tick


class MyStrategy(Strategy):
    """One-line description shown in the GUI strategy picker."""

    # ─── Metadata (shown in GUI) ────────────────────────────────────
    name: ClassVar[str] = "My Strategy"
    description: ClassVar[str] = "Detailed description for the GUI tooltip / details panel."
    author: ClassVar[str] = "Your name"
    version: ClassVar[str] = "0.1.0"

    # ─── Required: which timeframes do you subscribe to? ────────────
    # Use the `Timeframe` enum, not raw strings. Supported values:
    # Timeframe.S1, Timeframe.M1, Timeframe.M5, Timeframe.M15.
    timeframes: ClassVar[Sequence[Timeframe]] = (Timeframe.M5,)

    # ─── Optional: how many bars to consume silently before on_start ─
    # Useful if your indicators need history before producing values.
    warmup_bars: ClassVar[int] = 0

    # ─── Parameters (optimizable) ───────────────────────────────────
    # Declare as class attributes. GUI auto-generates editors.
    period = IntParam(default=14, low=5, high=50, step=1)
    threshold = FloatParam(default=0.5, low=0.1, high=1.0, step=0.05)
    direction = CategoricalParam(default="both", choices=["long_only", "short_only", "both"])

    # ─── Optional: bind a regime detector ───────────────────────────
    # detector = AdxTrendDetector(threshold=25)

    # ─── Lifecycle hooks ────────────────────────────────────────────

    def on_start(self, ctx: StrategyContext) -> None:
        """Called once before the first bar/tick. Initialize state here."""

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        """Called on every closed bar of a declared timeframe.

        `bar.timeframe` tells you which TF this bar belongs to if your
        strategy subscribes to more than one.
        """
        sma = ctx.indicator("sma", period=self.period).value
        if sma is None:
            return

        # Example: enter long if price above SMA, no position yet.
        last = ctx.last_bar(Timeframe.M5)
        if last is not None and last.close > sma and ctx.position().is_flat():
            ctx.buy(qty=1)

    def on_tick(self, ctx: StrategyContext, tick: Tick) -> None:
        """Optional. Never fired in Phase-3 backtest (bar-driven).
        Will fire in live mode (Phase 6). Only override if needed.
        """

    def on_fill(self, ctx: StrategyContext, fill: Fill, trade: Trade | None) -> None:
        """Optional. Called on every fill of one of this strategy's orders.

        `trade` is the closed `Trade` when the fill reduced or fully
        closed the current position; `None` when the fill opened or grew
        a position. A reversal fires twice: first the closing leg with
        `trade` set, then the opening leg with `trade=None`.
        """
        ctx.log().info("fill", price=fill.price, qty=fill.qty, has_trade=trade is not None)

    def on_stop(self, ctx: StrategyContext) -> None:
        """Called once at the end. Cleanup, final logs."""
