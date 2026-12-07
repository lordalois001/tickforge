"""V-P3-Ind: Accuracy of built-in indicators against pandas references.

Loads 3 months of M5 bars for NQ_100 from TimescaleDB, runs each built-in
indicator through `update(bar)` bar-by-bar, and compares against
formula-faithful pandas reference implementations (no third-party TA lib —
the formulas are unambiguous and the dependency mess from pandas-ta isn't
worth it; if a vendored implementation diverges from textbook pandas it's
nearly always a bug in OUR code).

Thresholds per family:
* SMA / EMA / WMA: max-abs-diff < 1e-6 (pure float arithmetic, identical
  algebra).
* Bollinger Bands: max-abs-diff < 1e-6 on middle, upper, and lower.
* RSI / ATR (Wilder-smoothed): max-abs-diff < 1e-4. Wilder-smoothing is
  recursive — small floating-point drift accumulates over thousands of
  bars but stays bounded; 1e-4 is the loosest realistic threshold that
  still catches off-by-one or seed bugs.
* MACD histogram: max-abs-diff < 1e-6 (EMA arithmetic; no Wilder).

If a divergence exceeds the threshold the report prints the bar index,
the timestamp, our value, the reference value, and abs-diff — not just a
generic "indicator X failed somewhere".

Run via:

    uv run python -m tests.integration.validation.p3_indicators_vs_reference
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
import polars as pl

from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import Bar, Timeframe
from tickforge.indicators.base import Indicator
from tickforge.indicators.moving_averages import EMA, SMA, WMA
from tickforge.indicators.oscillators import MACD, RSI
from tickforge.indicators.volatility import ATR, BollingerBands

SYMBOL = "NQ_100"
START = datetime(2024, 2, 1, tzinfo=UTC)
END = datetime(2024, 5, 1, tzinfo=UTC)

# Thresholds per indicator family.
TOL_PLAIN = 1e-6  # SMA / EMA / WMA / BB / MACD-histogram
TOL_WILDER = 1e-4  # RSI / ATR


# ─── pandas reference formulas ─────────────────────────────────────────────


def _ref_sma(close: pd.Series, period: int) -> pd.Series:
    return close.rolling(period, min_periods=period).mean()


def _ref_ema(close: pd.Series, period: int) -> pd.Series:
    """EMA seeded with SMA at bar #period (matches our `EMA` implementation
    convention — not the pandas `adjust=False` default which seeds with
    the first observation)."""
    alpha = 2.0 / (period + 1)
    seed = close.rolling(period, min_periods=period).mean()
    out = pd.Series(np.nan, index=close.index, dtype=float)
    last = float("nan")
    for i, x in enumerate(close.to_numpy()):
        if i + 1 < period:
            continue
        last = float(seed.iloc[i]) if np.isnan(last) else alpha * float(x) + (1 - alpha) * last
        out.iloc[i] = last
    return out


def _ref_wma(close: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1, dtype=float)
    denom = weights.sum()

    def _wma_chunk(x: np.ndarray) -> float:
        return float((x * weights).sum() / denom)

    return close.rolling(period, min_periods=period).apply(_wma_chunk, raw=True)


def _ref_rsi(close: pd.Series, period: int) -> pd.Series:
    """Wilder RSI. Seed: average of the first `period` gains/losses (one
    starts at bar #period+1 since the first diff isn't defined). Same
    seeding the textbook (Wilder 1978) and our `RSI` use."""
    delta = close.diff()
    gains = delta.clip(lower=0.0)
    losses = -delta.clip(upper=0.0)
    n = len(close)
    rsi = pd.Series(np.nan, index=close.index, dtype=float)
    if n <= period:
        return rsi
    avg_gain = float(gains.iloc[1 : period + 1].mean())
    avg_loss = float(losses.iloc[1 : period + 1].mean())
    rsi.iloc[period] = _rsi_from_avgs(avg_gain, avg_loss)
    for i in range(period + 1, n):
        avg_gain = (avg_gain * (period - 1) + float(gains.iloc[i])) / period
        avg_loss = (avg_loss * (period - 1) + float(losses.iloc[i])) / period
        rsi.iloc[i] = _rsi_from_avgs(avg_gain, avg_loss)
    return rsi


def _rsi_from_avgs(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _ref_macd_hist(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    fast_ema = _ref_ema(close, fast)
    slow_ema = _ref_ema(close, slow)
    macd_line = fast_ema - slow_ema
    # Signal: EMA of the macd_line, seeded the same way as our MACD's
    # signal_line (SMA-seeded at the `signal`-th non-NaN entry).
    return macd_line - _ref_ema_of_series(macd_line, signal)


def _ref_ema_of_series(series: pd.Series, period: int) -> pd.Series:
    alpha = 2.0 / (period + 1)
    out = pd.Series(np.nan, index=series.index, dtype=float)
    valid = series.dropna()
    if len(valid) < period:
        return out
    seed = float(valid.iloc[:period].mean())
    out.loc[valid.index[period - 1]] = seed
    last = seed
    for ts, v in valid.iloc[period:].items():
        last = alpha * float(v) + (1 - alpha) * last
        out.loc[ts] = last
    return out


def _ref_bbands(
    close: pd.Series, period: int = 20, k: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series]:
    middle = close.rolling(period, min_periods=period).mean()
    # Use population stdev (ddof=0) — matches our implementation.
    std = close.rolling(period, min_periods=period).std(ddof=0)
    upper = middle + k * std
    lower = middle - k * std
    return middle, upper, lower


def _ref_atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    # tr[0] is NaN (no prev_close); first valid TR is at index 1.
    n = len(close)
    out = pd.Series(np.nan, index=close.index, dtype=float)
    if n < period + 1:
        return out
    seed = float(tr.iloc[1 : period + 1].mean())
    out.iloc[period] = seed
    last = seed
    for i in range(period + 1, n):
        last = (last * (period - 1) + float(tr.iloc[i])) / period
        out.iloc[i] = last
    return out


# ─── helpers ───────────────────────────────────────────────────────────────


def _bars_from_df(df: pl.DataFrame) -> list[Bar]:
    """Convert a Polars DataFrame in BAR_SCHEMA to a list of Bars."""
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


def _run_single_output(factory: Callable[[], Indicator], bars: list[Bar]) -> list[float | None]:
    inst = factory()
    out: list[float | None] = []
    for bar in bars:
        inst.update(bar)
        out.append(inst.value)
    return out


def _diff_report(
    name: str,
    ours: list[float | None],
    ref: pd.Series,
    times: list[datetime],
    tol: float,
) -> dict[str, Any]:
    """Compare two parallel value series; report worst diff + threshold pass."""
    n = len(ours)
    assert len(ref) == n, f"{name}: length mismatch ours={n} ref={len(ref)}"
    # Pair-wise diff over indices where BOTH values are non-None / non-NaN.
    diffs: list[tuple[int, float, float, float]] = []
    for i, (a, b) in enumerate(zip(ours, ref.to_numpy(), strict=True)):
        if a is None:
            continue
        if isinstance(b, float) and np.isnan(b):
            continue
        d = abs(float(a) - float(b))
        diffs.append((i, float(a), float(b), d))
    if not diffs:
        return {"indicator": name, "max_abs_diff": None, "n_compared": 0, "pass": False}

    worst = max(diffs, key=lambda x: x[3])
    n_over = sum(1 for _, _, _, d in diffs if d > tol)
    result: dict[str, Any] = {
        "indicator": name,
        "n_compared": len(diffs),
        "max_abs_diff": worst[3],
        "max_diff_at_index": worst[0],
        "max_diff_at_time": times[worst[0]].isoformat(),
        "ours_at_worst": worst[1],
        "ref_at_worst": worst[2],
        "tolerance": tol,
        "n_over_tolerance": n_over,
        "pass": worst[3] < tol,
    }
    # Print up to 5 worst divergences if outside tolerance.
    if not result["pass"]:
        worst5 = sorted(diffs, key=lambda x: x[3], reverse=True)[:5]
        result["top5_divergences"] = [
            {
                "index": i,
                "time": times[i].isoformat(),
                "ours": a,
                "ref": b,
                "abs_diff": d,
            }
            for i, a, b, d in worst5
        ]
    return result


# ─── main ──────────────────────────────────────────────────────────────────


async def main() -> dict[str, Any]:
    async with BarRepository.from_settings() as repo:
        df = await repo.get_bars(SYMBOL, Timeframe.M5, START, END)
    n_bars = df.height
    bars = _bars_from_df(df)
    close = pd.Series(df["close"].to_numpy(), dtype=float)
    high = pd.Series(df["high"].to_numpy(), dtype=float)
    low = pd.Series(df["low"].to_numpy(), dtype=float)
    times = list(df["time"].to_list())

    reports: list[dict[str, Any]] = []

    # ─── SMA(20) ─────────────────────────────────────────────────────────
    ours = _run_single_output(lambda: SMA(timeframe=Timeframe.M5, period=20), bars)
    reports.append(_diff_report("SMA(20)", ours, _ref_sma(close, 20), times, TOL_PLAIN))

    # ─── EMA(20) ─────────────────────────────────────────────────────────
    ours = _run_single_output(lambda: EMA(timeframe=Timeframe.M5, period=20), bars)
    reports.append(_diff_report("EMA(20)", ours, _ref_ema(close, 20), times, TOL_PLAIN))

    # ─── WMA(20) ─────────────────────────────────────────────────────────
    ours = _run_single_output(lambda: WMA(timeframe=Timeframe.M5, period=20), bars)
    reports.append(_diff_report("WMA(20)", ours, _ref_wma(close, 20), times, TOL_PLAIN))

    # ─── RSI(14) ─────────────────────────────────────────────────────────
    ours = _run_single_output(lambda: RSI(timeframe=Timeframe.M5, period=14), bars)
    reports.append(_diff_report("RSI(14)", ours, _ref_rsi(close, 14), times, TOL_WILDER))

    # ─── MACD(12,26,9) histogram ────────────────────────────────────────
    ours = _run_single_output(
        lambda: MACD(timeframe=Timeframe.M5, fast=12, slow=26, signal=9), bars
    )
    reports.append(
        _diff_report("MACD-hist(12,26,9)", ours, _ref_macd_hist(close, 12, 26, 9), times, TOL_PLAIN)
    )

    # ─── Bollinger Bands(20, 2) — middle ────────────────────────────────
    bb_instances: list[BollingerBands] = []
    middle_vals: list[float | None] = []
    upper_vals: list[float | None] = []
    lower_vals: list[float | None] = []
    bb = BollingerBands(timeframe=Timeframe.M5, period=20, k=2.0)
    for bar in bars:
        bb.update(bar)
        middle_vals.append(bb.value)
        upper_vals.append(bb.upper_at(0))
        lower_vals.append(bb.lower_at(0))
    bb_instances.append(bb)
    ref_mid, ref_up, ref_lo = _ref_bbands(close, 20, 2.0)
    reports.append(_diff_report("BB(20,2)-middle", middle_vals, ref_mid, times, TOL_PLAIN))
    reports.append(_diff_report("BB(20,2)-upper", upper_vals, ref_up, times, TOL_PLAIN))
    reports.append(_diff_report("BB(20,2)-lower", lower_vals, ref_lo, times, TOL_PLAIN))

    # ─── ATR(14) ────────────────────────────────────────────────────────
    ours = _run_single_output(lambda: ATR(timeframe=Timeframe.M5, period=14), bars)
    reports.append(_diff_report("ATR(14)", ours, _ref_atr(high, low, close, 14), times, TOL_WILDER))

    overall_pass = all(r["pass"] for r in reports)
    summary = {
        "validation": "P3-indicators-vs-reference",
        "symbol": SYMBOL,
        "data_range": {"start": START.isoformat(), "end": END.isoformat()},
        "n_m5_bars": n_bars,
        "overall_pass": overall_pass,
        "indicators": reports,
    }
    print(json.dumps(summary, indent=2, default=str))
    return summary


if __name__ == "__main__":
    asyncio.run(main())
