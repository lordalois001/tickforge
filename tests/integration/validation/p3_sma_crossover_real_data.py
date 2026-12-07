"""V-P3-Strat: SMA-crossover (indicator-based) on 3mo NQ_100 + V-B parity.

Two strategies, identical trading rules, different SMA sources:

* Indicator-based: pulls SMAs from `ctx.indicator("sma", period=N)`.
* Manual: rolling-sum from `ctx.history(M5, n=SLOW)`.

We run both via the SAME engine over the same 3 months of M5 NQ_100 bars
(pulled once from TimescaleDB) and check:

1. The indicator-based run is plausible (Sharpe ∈ [-2, 2], win-rate
   ∈ [30%, 70%], trade count within ±10% of the cross count).
2. Indicator-based and manual produce IDENTICAL trades on real data —
   the unit-test equivalence held on a synthetic sinusoid; this is the
   real-data confirmation.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

SYMBOL = "NQ_100"
START = datetime(2024, 2, 1, tzinfo=UTC)
END = datetime(2024, 5, 1, tzinfo=UTC)
FAST = 20
SLOW = 50


# Two equivalent strategies, different SMA implementations.


class SmaCrossoverIndicator(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.prev_diff: float | None = None
        self.crosses = 0

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        fast = ctx.indicator("sma", period=FAST).value
        slow = ctx.indicator("sma", period=SLOW).value
        if fast is None or slow is None:
            return
        diff = fast - slow
        if self.prev_diff is not None:
            crossed_up = self.prev_diff <= 0 < diff
            crossed_down = self.prev_diff >= 0 > diff
            if crossed_up or crossed_down:
                self.crosses += 1
            if crossed_up and ctx.position().is_flat():
                ctx.buy(qty=1)
            elif crossed_down and not ctx.position().is_flat():
                pos = ctx.position()
                ctx.sell(qty=pos.qty)
        self.prev_diff = diff


class SmaCrossoverManual(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    def __init__(self) -> None:
        self.prev_diff: float | None = None
        self.crosses = 0

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        h = ctx.history(Timeframe.M5, n=SLOW)
        if h.height < SLOW:
            return
        closes = h["close"].to_list()
        fast = sum(closes[-FAST:]) / FAST
        slow = sum(closes) / SLOW
        diff = fast - slow
        if self.prev_diff is not None:
            crossed_up = self.prev_diff <= 0 < diff
            crossed_down = self.prev_diff >= 0 > diff
            if crossed_up or crossed_down:
                self.crosses += 1
            if crossed_up and ctx.position().is_flat():
                ctx.buy(qty=1)
            elif crossed_down and not ctx.position().is_flat():
                pos = ctx.position()
                ctx.sell(qty=pos.qty)
        self.prev_diff = diff


async def _load_s1_bars() -> list[Bar]:
    """Pull S1 bars across the validation range so the engine can iterate
    over them and let its BarBuilder derive M5 closes naturally. Pulling
    M5 directly would bypass the engine's per-bar matching loop and skip
    fill latency."""
    async with BarRepository.from_settings() as repo:
        df = await repo.get_bars(SYMBOL, Timeframe.S1, START, END)
    bars: list[Bar] = []
    for row in df.iter_rows(named=True):
        bars.append(
            Bar(
                time=row["time"],
                symbol=row["symbol"],
                timeframe=Timeframe(row["timeframe"]),
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
                tick_count=row["tick_count"],
                buy_volume=row.get("buy_volume"),
                sell_volume=row.get("sell_volume"),
                vwap=row.get("vwap"),
            )
        )
    return bars


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol=SYMBOL,
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=5.0,  # NQ point value comes out via tick_value/tick_size = 20
    )


async def main() -> dict[str, Any]:
    bars = await _load_s1_bars()
    info = _info()
    engine = BacktestEngine()

    indicator = SmaCrossoverIndicator()
    res_indicator = engine.run_with_bars(indicator, bars=bars, symbol_info=info)

    manual = SmaCrossoverManual()
    res_manual = engine.run_with_bars(manual, bars=bars, symbol_info=info)

    # ─── Indicator-based plausibility ────────────────────────────────────
    sharpe = res_indicator.metrics.get("sharpe")
    win_rate = res_indicator.metrics.get("win_rate")
    n_trades = len(res_indicator.trades)
    expected_trades_from_crosses = indicator.crosses // 2

    sharpe_pass = sharpe is None or -2 <= sharpe <= 2
    win_rate_pass = win_rate is None or 0.30 <= win_rate <= 0.70
    trade_count_pass = (indicator.crosses == 0 and n_trades == 0) or abs(
        n_trades - expected_trades_from_crosses
    ) <= max(2, expected_trades_from_crosses // 10)

    # ─── Parity: indicator-based == manual ───────────────────────────────
    parity_trades_count_match = len(res_indicator.trades) == len(res_manual.trades)
    parity_cash_match = abs(res_indicator.final_cash - res_manual.final_cash) <= 1e-6

    if parity_trades_count_match:
        max_pnl_diff = 0.0
        for ti, tm in zip(res_indicator.trades, res_manual.trades, strict=True):
            max_pnl_diff = max(max_pnl_diff, abs(ti.gross_pnl - tm.gross_pnl))
        parity_pnl_match = max_pnl_diff < 1e-6
    else:
        parity_pnl_match = False
        max_pnl_diff = float("inf")

    summary = {
        "validation": "P3-sma-crossover-real-data",
        "symbol": SYMBOL,
        "data_range": {"start": START.isoformat(), "end": END.isoformat()},
        "n_s1_bars": len(bars),
        # Indicator-based run
        "indicator_based": {
            "n_trades": n_trades,
            "n_crosses": indicator.crosses,
            "expected_trades_from_crosses": expected_trades_from_crosses,
            "trade_count_pass": trade_count_pass,
            "sharpe": sharpe,
            "sharpe_pass": sharpe_pass,
            "win_rate": win_rate,
            "win_rate_pass": win_rate_pass,
            "max_drawdown": res_indicator.metrics.get("max_drawdown"),
            "profit_factor": res_indicator.metrics.get("profit_factor"),
            "total_return": res_indicator.metrics.get("total_return"),
            "final_cash": res_indicator.final_cash,
        },
        # Manual run (for parity)
        "manual": {
            "n_trades": len(res_manual.trades),
            "final_cash": res_manual.final_cash,
        },
        # Parity verdict
        "parity": {
            "trades_count_match": parity_trades_count_match,
            "max_per_trade_pnl_diff": max_pnl_diff,
            "pnl_match": parity_pnl_match,
            "cash_match": parity_cash_match,
        },
        "overall_pass": all(
            [
                sharpe_pass,
                win_rate_pass,
                trade_count_pass,
                parity_trades_count_match,
                parity_pnl_match,
                parity_cash_match,
            ]
        ),
    }
    print(json.dumps(summary, indent=2, default=str))
    return summary


if __name__ == "__main__":
    asyncio.run(main())
