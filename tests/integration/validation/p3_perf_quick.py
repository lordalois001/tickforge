"""V-P3-Perf: quick perf check for SMA(20) and RSI(14) on 100k bars.

Targets the user-facing wall-clock budget:
* SMA(20) incremental over 100k bars < 100 ms.
* RSI(14) incremental over 100k bars < 200 ms.

Also runs `batch_compute` once over the same data and reports the ratio
batch / incremental — a sanity check that batch isn't dramatically
slower than incremental (or vice versa), since both implementations
should agree on the algorithm and broadly on cost. We don't compare
against a polars-rolling-mean baseline — that would tell us "are we
slower than C kernels in polars?", which we already know we are: our
pure-Python sliding sum is intentional for Phase 3 (no Numba per
CLAUDE.md decision #4). The check is about regressions, not absolute
speed.

Run via:

    uv run python -m tests.integration.validation.p3_perf_quick
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl

from tradeview.data.types import BAR_SCHEMA, Bar, Timeframe
from tradeview.indicators.moving_averages import SMA
from tradeview.indicators.oscillators import RSI

N = 100_000
SMA_BUDGET_MS = 100.0
RSI_BUDGET_MS = 200.0


def _bars(n: int) -> list[Bar]:
    """Deterministic synthetic bar sequence."""
    start = datetime(2024, 1, 1, tzinfo=UTC)
    return [
        Bar(
            time=start + timedelta(seconds=i),
            symbol="X",
            timeframe=Timeframe.S1,
            open=100.0 + (i % 100) * 0.01,
            high=100.0 + (i % 100) * 0.01 + 0.25,
            low=100.0 + (i % 100) * 0.01 - 0.25,
            close=100.0 + (i % 100) * 0.01,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


def _bars_to_df(bars: list[Bar]) -> pl.DataFrame:
    rows = [
        {
            "time": b.time,
            "symbol": b.symbol,
            "timeframe": b.timeframe.value,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "tick_count": b.tick_count,
            "buy_volume": b.buy_volume,
            "sell_volume": b.sell_volume,
            "vwap": b.vwap,
        }
        for b in bars
    ]
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


def _time_incremental(factory: Any, bars: list[Bar]) -> float:
    """Return wall-clock seconds for the full incremental run."""
    inst = factory()
    t0 = time.perf_counter()
    for bar in bars:
        inst.update(bar)
    return time.perf_counter() - t0


def _time_batch(factory: Any, df: pl.DataFrame) -> float:
    inst = factory()
    t0 = time.perf_counter()
    inst.batch_compute(df)
    return time.perf_counter() - t0


def main() -> dict[str, Any]:
    bars = _bars(N)
    df = _bars_to_df(bars)

    sma_inc = _time_incremental(lambda: SMA(timeframe=Timeframe.S1, period=20), bars) * 1000.0
    sma_batch = _time_batch(lambda: SMA(timeframe=Timeframe.S1, period=20), df) * 1000.0

    rsi_inc = _time_incremental(lambda: RSI(timeframe=Timeframe.S1, period=14), bars) * 1000.0
    rsi_batch = _time_batch(lambda: RSI(timeframe=Timeframe.S1, period=14), df) * 1000.0

    summary = {
        "validation": "P3-perf-quick",
        "n_bars": N,
        "sma_20": {
            "incremental_ms": sma_inc,
            "batch_ms": sma_batch,
            "budget_ms": SMA_BUDGET_MS,
            "pass": sma_inc < SMA_BUDGET_MS,
            "batch_over_incremental_ratio": sma_batch / sma_inc if sma_inc > 0 else None,
        },
        "rsi_14": {
            "incremental_ms": rsi_inc,
            "batch_ms": rsi_batch,
            "budget_ms": RSI_BUDGET_MS,
            "pass": rsi_inc < RSI_BUDGET_MS,
            "batch_over_incremental_ratio": rsi_batch / rsi_inc if rsi_inc > 0 else None,
        },
        "overall_pass": sma_inc < SMA_BUDGET_MS and rsi_inc < RSI_BUDGET_MS,
    }
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    main()
