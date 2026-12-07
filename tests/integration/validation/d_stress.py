"""V-D: Stress tests + performance scaling.

* Empty data range → graceful (no crash, empty event log).
* Strategy that never trades → empty metrics but no crash.
* Strategy that trades on every M5 callback → finishes in reasonable time.
* 1d / 30d / 90d backtests on the same trade-every-bar strategy → measure
  bars/second and check the scaling is linear-ish.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import Bar, Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

SYMBOL = "NQ_100"
ANCHOR_END = datetime(2024, 5, 1, tzinfo=UTC)


class NeverTradesStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


class TradeEveryBarStrategy(Strategy):
    """Alternates buy/sell on every M5 callback (one contract)."""

    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self._next_action: str = "buy"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pos = ctx.position()
        if pos.is_flat():
            ctx.buy(qty=1)
            self._next_action = "sell"
        else:
            ctx.sell(qty=pos.qty)


async def _empty_range(repo: BarRepository) -> dict[str, Any]:
    # Use a window that has no data in our ingest (pre-ingest history).
    start = datetime(2020, 1, 1, tzinfo=UTC)
    end = datetime(2020, 1, 2, tzinfo=UTC)
    engine = BacktestEngine(repo=repo)
    try:
        res = await engine.run(NeverTradesStrategy(), SYMBOL, start, end)
        return {
            "test": "empty_range",
            "pass": True,
            "equity_curve_height": res.equity_curve.height,
            "event_log_len": len(res.event_log),
            "trades": len(res.trades),
        }
    except Exception as exc:
        return {"test": "empty_range", "pass": False, "error": repr(exc)}


async def _never_trades(repo: BarRepository) -> dict[str, Any]:
    start = ANCHOR_END - timedelta(days=7)
    engine = BacktestEngine(repo=repo)
    try:
        res = await engine.run(NeverTradesStrategy(), SYMBOL, start, ANCHOR_END)
        return {
            "test": "never_trades",
            "pass": True,
            "equity_curve_height": res.equity_curve.height,
            "trades": len(res.trades),
            "metrics_sharpe": res.metrics.get("sharpe"),
        }
    except Exception as exc:
        return {"test": "never_trades", "pass": False, "error": repr(exc)}


async def _scaling(repo: BarRepository, days: int) -> dict[str, Any]:
    start = ANCHOR_END - timedelta(days=days)
    engine = BacktestEngine(repo=repo)
    t0 = time.perf_counter()
    res = await engine.run(TradeEveryBarStrategy(), SYMBOL, start, ANCHOR_END)
    elapsed = time.perf_counter() - t0
    n_bars = res.equity_curve.height
    bars_per_sec = n_bars / elapsed if elapsed > 0 else 0.0
    return {
        "test": f"scaling_{days}d",
        "days": days,
        "bars": n_bars,
        "trades": len(res.trades),
        "elapsed_seconds": elapsed,
        "bars_per_second": bars_per_sec,
    }


async def main() -> dict[str, Any]:
    async with BarRepository.from_settings() as repo:
        empty_res = await _empty_range(repo)
        never_res = await _never_trades(repo)
        d1 = await _scaling(repo, 1)
        d30 = await _scaling(repo, 30)
        d90 = await _scaling(repo, 90)

    # Scaling sanity: bars_per_second should not collapse as data grows.
    bps_drop = d90["bars_per_second"] / d1["bars_per_second"] if d1["bars_per_second"] > 0 else 0
    # A linear engine keeps bars/sec roughly constant; ratio > 0.5 is fine.
    linear_pass = bps_drop > 0.5

    summary = {
        "validation": "D_stress",
        "empty_range": empty_res,
        "never_trades": never_res,
        "scaling": {"1d": d1, "30d": d30, "90d": d90},
        "bars_per_sec_ratio_90d_to_1d": bps_drop,
        "linear_scaling_pass": linear_pass,
    }
    print(json.dumps(summary, indent=2, default=str))
    return summary


if __name__ == "__main__":
    asyncio.run(main())
