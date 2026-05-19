"""Template for new strategies. Copy and rename.

Files starting with underscore are ignored by the strategy discovery.
"""

from __future__ import annotations

from tradeview.optimization.params import CategoricalParam, FloatParam, IntParam

from tradeview.strategy import Strategy, StrategyContext


class MyStrategy(Strategy):
    """One-line description shown in the GUI strategy picker."""

    # ─── Metadata (shown in GUI) ────────────────────────────────────
    name = "My Strategy"
    description = "Detailed description for the GUI tooltip / details panel."
    author = "Your name"
    version = "0.1.0"

    # ─── Required: which timeframes do you subscribe to? ────────────
    timeframes = ("5m",)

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
        self.last_signal_time = None

    def on_bar(self, ctx: StrategyContext, bar, timeframe: str) -> None:
        """Called on every closed bar of a subscribed timeframe."""
        if timeframe != "5m":
            return

        # Your logic here
        sma = ctx.indicator("sma", period=self.period).value
        if sma is None:
            return

        # Example: enter long if price above SMA, no position yet
        if ctx.last_bar("5m").close > sma and ctx.position().is_flat:
            ctx.buy(qty=1, tag="entry")

    def on_tick(self, ctx: StrategyContext, tick) -> None:
        """Optional. Called on every 1s tick. Only override if needed."""
        pass

    def on_fill(self, ctx: StrategyContext, fill) -> None:
        """Optional. Called when one of your orders gets filled."""
        ctx.log("fill", price=fill.price, qty=fill.qty)

    def on_stop(self, ctx: StrategyContext) -> None:
        """Called once at the end. Cleanup, final logs."""
        pass
