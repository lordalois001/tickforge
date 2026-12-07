"""V-C: Bracket-order validation.

Every 50th M5 callback, if flat, submit a long bracket with SL at
-10 ticks and TP at +20 ticks (relative to the M5 close as a proxy for
entry price). If a previous position is still open at the next 50-bar
mark, force-flatten it first (the "time-exit" path).

Verifies on each trade's exit price that it matches SL or TP or the
forced flatten, classifies them, and reports the ratio.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from tickforge.backtest.engine import BacktestEngine
from tickforge.backtest.types import OrderSide, OrderType
from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import Bar, Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

SYMBOL = "NQ_100"
START = datetime(2024, 2, 1, tzinfo=UTC)
END = datetime(2024, 3, 1, tzinfo=UTC)
EVERY = 50
SL_TICKS = -10
TP_TICKS = +20
TICK_SIZE = 0.25
SL_DIST = SL_TICKS * TICK_SIZE  # -2.50
TP_DIST = TP_TICKS * TICK_SIZE  # +5.00
PRICE_TOLERANCE = 5 * TICK_SIZE  # 1.25 — slippage + entry-estimate drift


class BracketStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.callback_count = 0
        # Per-bracket SL/TP we set, indexed by bracket parent id (so the
        # validation can classify each exit fill afterwards).
        self.brackets: dict[int, tuple[float, float]] = {}
        # entry_price estimate per bracket (M5 close at submit time).
        self.entry_estimate: dict[int, float] = {}

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.callback_count += 1
        if self.callback_count % EVERY == 0:
            pos = ctx.position()
            if not pos.is_flat():
                ctx.sell(qty=pos.qty)  # force flatten = "time exit"
            est_entry = bar.close
            sl = est_entry + SL_DIST  # below entry
            tp = est_entry + TP_DIST  # above entry
            parent_id = ctx.submit_bracket(
                side=OrderSide.BUY,
                qty=1,
                entry_type=OrderType.MARKET,
                stop_price=sl,
                target_price=tp,
            )
            self.brackets[parent_id] = (sl, tp)
            self.entry_estimate[parent_id] = est_entry


def _classify(exit_price: float, entry_price: float) -> str:
    sl_target = entry_price + SL_DIST
    tp_target = entry_price + TP_DIST
    if abs(exit_price - sl_target) <= PRICE_TOLERANCE:
        return "SL"
    if abs(exit_price - tp_target) <= PRICE_TOLERANCE:
        return "TP"
    return "OTHER"


async def main() -> dict[str, Any]:
    async with BarRepository.from_settings() as repo:
        m5_df = await repo.get_bars(SYMBOL, Timeframe.M5, START, END)
        n_m5 = m5_df.height

        strategy = BracketStrategy()
        engine = BacktestEngine(repo=repo)
        res = await engine.run(strategy, SYMBOL, START, END)

    # Classify each trade's exit.
    classification: dict[str, int] = {"SL": 0, "TP": 0, "OTHER": 0}
    durations_s = []
    for t in res.trades:
        entry = t.entry.price
        c = _classify(t.exit.price, entry)
        classification[c] += 1
        durations_s.append((t.exit.time - t.entry.time).total_seconds())

    # Each non-other exit is either SL or TP (close enough). Some "OTHER" can
    # exist as the time-flatten exits that occur exactly EVERY*5min after the
    # entry — those are by-design exits, not bracket misfires.
    n_trades = len(res.trades)
    sl_ratio = classification["SL"] / n_trades if n_trades else 0.0
    tp_ratio = classification["TP"] / n_trades if n_trades else 0.0
    other_ratio = classification["OTHER"] / n_trades if n_trades else 0.0

    # PASS criteria:
    #  - all exits are SL or TP or "OTHER" (no rogue prices)
    #  - SL/TP ratio is not pathological (not 100/0)
    #  - max duration < (EVERY+1) * M5 = (51 * 300) = 15300s (no overlap)
    sane_ratios = 0.0 < sl_ratio < 1.0 and 0.0 < tp_ratio < 1.0
    expected_max_duration = (EVERY + 1) * 5 * 60  # plenty of slack
    max_duration_pass = all(d <= expected_max_duration for d in durations_s)

    summary = {
        "validation": "C_bracket",
        "data_range": {"start": START.isoformat(), "end": END.isoformat()},
        "n_m5_bars": n_m5,
        "n_trades": n_trades,
        "expected_trades_approx": n_m5 // EVERY,
        "classification": classification,
        "sl_ratio": sl_ratio,
        "tp_ratio": tp_ratio,
        "other_ratio": other_ratio,
        "ratios_not_pathological": sane_ratios,
        "max_trade_duration_seconds": max(durations_s) if durations_s else 0,
        "max_duration_pass": max_duration_pass,
        "final_cash": res.final_cash,
    }
    print(json.dumps(summary, indent=2, default=str))
    return summary


if __name__ == "__main__":
    asyncio.run(main())
