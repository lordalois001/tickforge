"""Strategy ABC — the minimum interface the backtest engine calls.

Phase 2 supports only `on_bar(ctx, bar)` for higher timeframes (M1, M5, M15)
plus optional `on_start` / `on_end` hooks. The full Strategy API with
parameter declarations, indicators, and `on_tick` lands in Phase 3.

A strategy declares which timeframes it cares about via the `timeframes`
class attribute. The engine spawns one `BarBuilder` per declared timeframe
and routes the resulting closed bars through `on_bar`. Per
`docs/backtest-semantics.md`, the strategy never sees the still-forming
bar or any future data.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, ClassVar

from tradeview.data.types import Timeframe

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tradeview.data.types import Bar
    from tradeview.strategy.context import StrategyContext

__all__ = ["Strategy"]


class Strategy(ABC):
    """Subclass and implement `on_bar`.

    Override `timeframes` to declare which higher-TF callbacks you want.
    Order matters: bars arrive in the order their bucket closes (e.g. M1
    fires every 60s, M5 every 300s; in the same 1s tick that closes both
    an M5 and the M1 inside it, M1 fires first).
    """

    timeframes: ClassVar[Sequence[Timeframe]] = (Timeframe.M1,)

    @abstractmethod
    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        """Called once per closed bar of a declared timeframe.

        Orders placed via `ctx.buy / sell / submit_bracket` go to the
        pending queue and become eligible for matching against the **next**
        1s bar — never the current one. This is the latency invariant.
        """

    def on_start(self, ctx: StrategyContext) -> None:  # noqa: B027
        """Called once before the first 1s bar. Default: no-op (intentionally
        not abstract — strategies usually don't need it)."""

    def on_end(self, ctx: StrategyContext) -> None:  # noqa: B027
        """Called once after the last 1s bar. Default: no-op."""
