"""V-P3-Err: Strategy-API error-handling exercises.

Three negative-path cases that must raise with a clear, actionable error
message:

1. Strategy asks `ctx.indicator(..., timeframe=X)` where X is not in
   `strategy.timeframes`.
2. A Strategy subclass without `version`.
3. A Strategy subclass with `timeframes = ()`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _info() -> SymbolInfo:
    return SymbolInfo(symbol="TEST", asset_class=AssetClass.FUTURE, tick_size=0.25, tick_value=5.0)


def _make_bars(n: int) -> list[Bar]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    return [
        Bar(
            time=start + timedelta(seconds=i),
            symbol="TEST",
            timeframe=Timeframe.S1,
            open=100.0,
            high=100.25,
            low=99.75,
            close=100.0,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


def case_indicator_undeclared_timeframe() -> dict[str, Any]:
    class BadStrategy(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M1,)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            # Ask for indicator on M5, but we only declared M1.
            ctx.indicator("sma", period=2, timeframe=Timeframe.M5)

    engine = BacktestEngine()
    try:
        engine.run_with_bars(BadStrategy(), bars=_make_bars(180), symbol_info=_info())
    except ValueError as e:
        msg = str(e)
        return {
            "case": "indicator_undeclared_timeframe",
            "raised": "ValueError",
            "message_contains_helpful_hint": "not declared" in msg and ("M1" in msg or "1m" in msg),
            "message": msg,
            "pass": True,
        }
    return {"case": "indicator_undeclared_timeframe", "raised": None, "pass": False}


def case_missing_version() -> dict[str, Any]:
    try:

        class NoVersion(Strategy):
            # version intentionally omitted
            timeframes = (Timeframe.M1,)

            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass

    except (TypeError, ValueError) as e:
        msg = str(e)
        return {
            "case": "missing_version",
            "raised": type(e).__name__,
            "message_contains_version": "version" in msg.lower(),
            "message": msg,
            "pass": True,
        }
    return {"case": "missing_version", "raised": None, "pass": False}


def case_empty_timeframes() -> dict[str, Any]:
    try:

        class EmptyTfs(Strategy):
            version = "0.1.0"
            timeframes = ()  # type: ignore[assignment]

            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass

    except (TypeError, ValueError) as e:
        msg = str(e)
        return {
            "case": "empty_timeframes",
            "raised": type(e).__name__,
            "message_contains_timeframe": "timeframe" in msg.lower(),
            "message": msg,
            "pass": True,
        }
    return {"case": "empty_timeframes", "raised": None, "pass": False}


def main() -> dict[str, Any]:
    cases = [
        case_indicator_undeclared_timeframe(),
        case_missing_version(),
        case_empty_timeframes(),
    ]
    summary = {
        "validation": "P3-error-handling",
        "cases": cases,
        "overall_pass": all(c["pass"] for c in cases),
    }
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    main()
