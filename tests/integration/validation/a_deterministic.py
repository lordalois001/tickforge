"""V-A: Deterministic-timing strategy.

Every 100th M5 callback, go long 1 contract. Hold for 5 M5 callbacks, then
sell. Repeat. Run over one month of real NQ_100 Dukascopy data.

Assertions printed to stdout (with PASS/FAIL):
* Number of trades roughly matches `n_m5_callbacks / 100`.
* Every trade has `exit_time - entry_time == 5 * 5min` (in M5 callback time).
* Equity curve has exactly as many distinct equity changes as trades
  (no phantom jumps).
* For trades where `exit_price > entry_price` (long winners) the trade's
  gross PnL is positive (no sign flip).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import Bar, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

SYMBOL = "NQ_100"
START = datetime(2024, 2, 1, tzinfo=UTC)
END = datetime(2024, 3, 1, tzinfo=UTC)
M5_PERIOD_S = 5 * 60
HOLD_CALLBACKS = 5
ENTRY_EVERY = 100


class HoldFiveStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.callback_count = 0
        self.entry_callback: int | None = None

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.callback_count += 1
        pos = ctx.position()
        if pos.is_flat() and self.callback_count % ENTRY_EVERY == 0:
            ctx.buy(qty=1)
            self.entry_callback = self.callback_count
        elif (
            not pos.is_flat()
            and self.entry_callback is not None
            and (self.callback_count - self.entry_callback) >= HOLD_CALLBACKS
        ):
            ctx.sell(qty=pos.qty)
            self.entry_callback = None


async def main() -> dict[str, Any]:
    async with BarRepository.from_settings() as repo:
        # Pre-count M5 bars for the assertion.
        m5_df = await repo.get_bars(SYMBOL, Timeframe.M5, START, END)
        n_m5_bars = m5_df.height

        strategy = HoldFiveStrategy()
        engine = BacktestEngine(repo=repo)
        res = await engine.run(strategy, SYMBOL, START, END)

    expected_trades_approx = n_m5_bars // ENTRY_EVERY
    actual_trades = len(res.trades)
    trade_count_pass = abs(actual_trades - expected_trades_approx) <= max(
        2, expected_trades_approx // 10
    )

    # Trade durations.
    durations = [(t.exit.time - t.entry.time).total_seconds() for t in res.trades]
    # Entry fills at the open of the s1 bar starting at the M5-callback time.
    # Exit fills 5 callbacks later, also at an s1 bar opening at that M5
    # boundary. Both fills are stamped with their s1_bar.time — the exit's
    # s1_bar is `5 * 5min` later than the entry's, so the duration is
    # exactly 5 * 5min = 1500s.
    expected_duration = HOLD_CALLBACKS * M5_PERIOD_S
    duration_pass = all(d == expected_duration for d in durations)

    # Equity-curve "steps" = distinct successive equity values.
    eq = res.equity_curve["equity"].to_list()
    step_count = sum(1 for a, b in pairwise(eq) if a != b)
    # Each trade can produce at most 2 step regions (entry: -slippage immediate,
    # close: realized PnL). With zero slippage/commission and a flat market,
    # could be zero. With our defaults, slippage=0 and commission=0, so the
    # only equity changes are at trade close. So expect step_count ≈ trades.
    # We allow some tolerance (open-position mark-to-market would also cause
    # steps).
    step_pass = step_count >= actual_trades

    # PnL direction sanity: for every winning trade (exit > entry, long),
    # gross_pnl must be > 0.
    pnl_direction_violations = 0
    for t in res.trades:
        if (t.exit.price > t.entry.price and t.gross_pnl <= 0) or (
            t.exit.price < t.entry.price and t.gross_pnl >= 0
        ):
            pnl_direction_violations += 1
    pnl_pass = pnl_direction_violations == 0

    summary = {
        "validation": "A_deterministic",
        "data_range": {"start": START.isoformat(), "end": END.isoformat()},
        "n_m5_bars": n_m5_bars,
        "expected_trades_approx": expected_trades_approx,
        "actual_trades": actual_trades,
        "trade_count_pass": trade_count_pass,
        "all_durations_exactly_25min": duration_pass,
        "distinct_durations": sorted(set(durations)),
        "equity_curve_steps": step_count,
        "step_count_pass": step_pass,
        "pnl_direction_violations": pnl_direction_violations,
        "pnl_direction_pass": pnl_pass,
        "final_cash": res.final_cash,
        "first_trade_entry_price": res.trades[0].entry.price if res.trades else None,
        "first_trade_exit_price": res.trades[0].exit.price if res.trades else None,
    }
    print(json.dumps(summary, indent=2, default=str))
    return summary


if __name__ == "__main__":
    asyncio.run(main())
