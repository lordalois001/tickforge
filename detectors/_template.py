"""Template for new regime detectors. Copy and rename.

A RegimeDetector classifies market state into discrete regimes. Strategies
use detectors either as a class attribute (`detector = MyDetector(...)`) or
via the StrategySwitcher / Configurations.

IMPORTANT: Each detector defines its OWN regime vocabulary. There are no
global regime labels. A trend detector has TREND_UP/TREND_DOWN/RANGE; a
breakout detector has BREAKOUT_UP/BREAKOUT_DOWN/REVERSAL/CONSOLIDATION; a
volatility detector has LOW_VOL/MID_VOL/HIGH_VOL. Pick whatever vocabulary
fits what your detector measures.

Files starting with underscore are ignored by the detector discovery.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from typing import ClassVar

from tickforge.data.types import Timeframe
from tickforge.optimization.params import FloatParam, IntParam
from tickforge.strategy.context import StrategyContext
from tickforge.strategy.regime import RegimeDetector


class MyRegime(Enum):
    """Define your own regime labels. Use UPPER_SNAKE_CASE.

    The labels should be specific to what your detector measures. Don't
    reuse another detector's vocabulary unless you genuinely classify the
    same thing.
    """

    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


class MyDetector(RegimeDetector):
    """One-line description shown in the GUI."""

    # ─── Metadata ───────────────────────────────────────────────────
    name: ClassVar[str] = "My Detector"
    description: ClassVar[str] = "Detailed description for the GUI."
    author: ClassVar[str] = "Your name"
    version: ClassVar[str] = "0.1.0"

    # ─── Output type ────────────────────────────────────────────────
    # This is what the GUI uses to auto-generate the assignment table
    # in Configurations. Every value of this enum becomes a row.
    regime_type = MyRegime

    # ─── Optional: default colors per regime ────────────────────────
    # Used to color chart background and timeline in replay/live.
    # User can override per-Configuration if they want.
    regime_colors: ClassVar[dict[MyRegime, str]] = {
        MyRegime.BULLISH: "#26A69A",  # teal (matches theme)
        MyRegime.BEARISH: "#EF5350",  # red
        MyRegime.NEUTRAL: "#8B97A8",  # neutral gray
    }

    # ─── Parameters (optimizable) ───────────────────────────────────
    threshold = FloatParam(default=0.0, low=-1.0, high=1.0, step=0.05)
    period = IntParam(default=20, low=5, high=100)

    # ─── Required: which timeframes ─────────────────────────────────
    # Use the `Timeframe` enum, not raw strings.
    timeframes: ClassVar[Sequence[Timeframe]] = (Timeframe.M15,)

    # ─── Classification ─────────────────────────────────────────────

    def on_start(self, ctx: StrategyContext) -> None:
        """Optional setup."""

    def classify(self, ctx: StrategyContext) -> MyRegime:
        """Return the current regime. Called on every bar of the
        subscribed timeframe."""
        sma = ctx.indicator("sma", period=self.period, timeframe=Timeframe.M15)
        if sma.value is None or sma.value_at(-5) is None:
            return MyRegime.NEUTRAL

        slope = (sma.value - sma.value_at(-5)) / sma.value_at(-5)
        if slope > self.threshold:
            return MyRegime.BULLISH
        elif slope < -self.threshold:
            return MyRegime.BEARISH
        else:
            return MyRegime.NEUTRAL
