"""V-P3-Cache: Indicator-cache hit verification.

A strategy that calls `ctx.indicator("sma", period=20)` three times inside
the SAME `on_bar` must produce only ONE actual `Indicator.update(bar)`
call per closed M5 bar, not three. The cache memoises by
`(name, params, timeframe)`.

We measure the effect by wrapping the cached SMA instance's `update`
with a counter that increments on every real call.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.indicators.base import Indicator
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

# Counter shared with the strategy; we increment it from a monkey-patched
# `update` on the *first* SMA instance the cache hands out.
UPDATE_CALLS: list[int] = [0]


class TripleAskStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.callbacks = 0
        self.requests = 0

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.callbacks += 1
        a = ctx.indicator("sma", period=20)
        b = ctx.indicator("sma", period=20)
        c = ctx.indicator("sma", period=20)
        assert a is b is c, "cache must hand out the same instance"
        self.requests += 3
        # Touch all three to be sure the cache hit is real.
        _ = a.value, b.value, c.value


def _wrap_update(inst: Indicator) -> None:
    """Monkey-patch `inst.update` to increment the global counter on every
    call. The wrap survives because the engine calls
    `inst.update(bar)` polymorphically via the cache's `update_for_bar`."""
    real_update = inst.update

    def wrapped(bar: Bar) -> None:
        UPDATE_CALLS[0] += 1
        real_update(bar)

    inst.update = wrapped  # type: ignore[method-assign]


def _make_bars(n: int, *, start_price: float = 100.0) -> list[Bar]:
    start = datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC)
    return [
        Bar(
            time=start + timedelta(seconds=i),
            symbol="TEST",
            timeframe=Timeframe.S1,
            open=start_price + i * 0.1,
            high=start_price + i * 0.1 + 0.25,
            low=start_price + i * 0.1 - 0.25,
            close=start_price + i * 0.1,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="TEST",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


def main() -> dict[str, Any]:
    UPDATE_CALLS[0] = 0
    bars = _make_bars(60 * 60)  # 1 hour of s1 → ~12 M5 closes (at t=300, 600, ...)
    strategy = TripleAskStrategy()
    engine = BacktestEngine()

    # We need access to the SMA instance the cache will create. Run a
    # short prefix first to populate the cache, then wrap, then run the
    # rest? Simpler: pre-create the cache entry by calling on the strategy
    # context manually. But we don't own the context.
    #
    # Cleanest: subclass and wrap on the first `on_bar`.
    seen = [False]
    real_on_bar = strategy.on_bar

    def wrapping_on_bar(ctx: StrategyContext, bar: Bar) -> None:
        if not seen[0]:
            inst = ctx.indicator("sma", period=20)
            _wrap_update(inst)
            seen[0] = True
        real_on_bar(ctx, bar)

    strategy.on_bar = wrapping_on_bar  # type: ignore[method-assign]
    engine.run_with_bars(strategy, bars=bars, symbol_info=_info())

    # First `on_bar` instantiates + wraps + lazy-prewarms with 0 history.
    # Subsequent M5 callbacks each cause exactly 1 update via the engine's
    # `update_for_bar` BEFORE on_bar runs (so the SMA in the FIRST on_bar
    # has seen the bar's M5 already, regardless of when we wrapped — the
    # first close arrives at t=300s callback, indicator is then wrapped,
    # subsequent calls then count). The exact relationship:
    #
    #   strategy.callbacks  = #M5 closes the strategy saw
    #   UPDATE_CALLS[0]    ≤ strategy.callbacks (we wrap AFTER one update)
    #   requests           = 3 * callbacks
    #
    # So the test is: UPDATE_CALLS << requests. Specifically, ratio ≤ 1
    # call per callback (one per closed bar), not 3.
    summary = {
        "validation": "P3-cache-effect",
        "n_callbacks": strategy.callbacks,
        "n_indicator_requests": strategy.requests,
        "n_actual_updates_after_wrap": UPDATE_CALLS[0],
        # The cache cuts requests by 3x: each callback requests 3 times but
        # the cache only forwards a single `update` per closed bar.
        "expected_updates_no_cache": strategy.requests,
        "ratio_actual_vs_no_cache": (
            UPDATE_CALLS[0] / strategy.requests if strategy.requests else None
        ),
        "cache_effective": UPDATE_CALLS[0] <= strategy.callbacks,
    }
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    main()
