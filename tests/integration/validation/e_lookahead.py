"""V-E: Look-ahead probe with real data.

An adversarial strategy that tries to peek at the future via every visible
API surface. The complement of `tests/unit/backtest/test_lookahead.py` —
this one runs against real Dukascopy data so any subtle real-world leak
(timezone games, off-by-one on bucket boundaries) would show up.

Probes:

1. `ctx.current_bar(M5).close` at the moment of `on_bar(bar)` must equal
   `bar.close` — i.e. the just-closed bar, never a future / forming bar.
2. `ctx.history(M5, n=1)` last row must be the same bar.
3. `ctx.history(M5, n=very_large)` returns at most `callback_count` bars.
4. `ctx.history(M5, n=-1)` / `n=0` returns empty.
5. There's no public `future` / `next_bar` / `peek` attribute on the
   context. Verified by attribute introspection.
6. Records `ctx.now - bar.time - tf.seconds` per callback — must always
   be exactly zero.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import Bar, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

SYMBOL = "NQ_100"
START = datetime(2024, 2, 5, tzinfo=UTC)
END = datetime(2024, 2, 12, tzinfo=UTC)


class AdversarialStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.callback_count = 0
        self.current_bar_matches_arg = 0
        self.current_bar_mismatches = 0
        self.history_last_matches = 0
        self.history_last_mismatches = 0
        self.over_request_capped = 0
        self.negative_n_returns_empty = True
        self.zero_n_returns_empty = True
        self.peek_attrs_found: list[str] = []
        self.now_minus_bar_close_deltas: list[float] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.callback_count += 1

        # 1: current_bar(tf) is the just-closed bar.
        cur = ctx.current_bar(Timeframe.M5)
        if cur is not None and cur.close == bar.close and cur.time == bar.time:
            self.current_bar_matches_arg += 1
        else:
            self.current_bar_mismatches += 1

        # 2: history(tf, 1) last row is the same bar.
        h1 = ctx.history(Timeframe.M5, n=1)
        if h1.height == 1 and h1["close"][0] == bar.close:
            self.history_last_matches += 1
        else:
            self.history_last_mismatches += 1

        # 3: over-requesting doesn't return more than we've observed.
        h_big = ctx.history(Timeframe.M5, n=1_000_000)
        if h_big.height <= self.callback_count:
            self.over_request_capped += 1

        # 4: negative / zero n returns empty.
        if ctx.history(Timeframe.M5, n=-1).height > 0:
            self.negative_n_returns_empty = False
        if ctx.history(Timeframe.M5, n=0).height > 0:
            self.zero_n_returns_empty = False

        # 5: probe for peek-style attribute names.
        for name in (
            "future",
            "next_bar",
            "peek",
            "next",
            "next_close",
            "_future",
            "lookahead",
        ):
            if hasattr(ctx, name) and name not in self.peek_attrs_found:
                self.peek_attrs_found.append(name)

        # 6: ctx.now equals bar.time + tf.seconds exactly (no drift).
        expected_now = bar.time + timedelta(seconds=bar.timeframe.seconds)
        delta = (ctx.now - expected_now).total_seconds()
        self.now_minus_bar_close_deltas.append(delta)


async def main() -> dict[str, Any]:
    async with BarRepository.from_settings() as repo:
        strategy = AdversarialStrategy()
        engine = BacktestEngine(repo=repo)
        await engine.run(strategy, SYMBOL, START, END)

    deltas = strategy.now_minus_bar_close_deltas
    summary = {
        "validation": "E_lookahead",
        "data_range": {"start": START.isoformat(), "end": END.isoformat()},
        "callbacks": strategy.callback_count,
        "current_bar_matches_arg": strategy.current_bar_matches_arg,
        "current_bar_mismatches": strategy.current_bar_mismatches,
        "history_last_matches": strategy.history_last_matches,
        "history_last_mismatches": strategy.history_last_mismatches,
        "over_request_capped_correctly": strategy.over_request_capped == strategy.callback_count,
        "negative_n_returns_empty": strategy.negative_n_returns_empty,
        "zero_n_returns_empty": strategy.zero_n_returns_empty,
        "peek_attrs_found": strategy.peek_attrs_found,
        "ctx_now_drift_max_abs_seconds": max(abs(d) for d in deltas) if deltas else 0,
        "ctx_now_drift_always_zero": all(d == 0 for d in deltas) if deltas else True,
    }

    summary["overall_pass"] = (
        strategy.current_bar_mismatches == 0
        and strategy.history_last_mismatches == 0
        and summary["over_request_capped_correctly"]
        and summary["negative_n_returns_empty"]
        and summary["zero_n_returns_empty"]
        and summary["peek_attrs_found"] == []
        and summary["ctx_now_drift_always_zero"]
    )

    print(json.dumps(summary, indent=2, default=str))
    return summary


if __name__ == "__main__":
    asyncio.run(main())
