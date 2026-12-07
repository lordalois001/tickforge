"""Backtest performance metrics.

Pure functions over `(time, equity)` Polars frames and `Trade` lists. Every
formula is documented inline so it can be verified against textbooks
(Sharpe, Sortino, Calmar, Max DD, profit factor).

Conventions:

* Returns are simple relative returns: `R_t = (E_t - E_{t-1}) / E_{t-1}`.
* `periods_per_year` defaults to 252 (trading-day Sharpe convention). For
  sub-daily backtests pass the corresponding annualisation factor (e.g.
  `60 * 24 * 252 = 362_880` for minute bars under a trading-day model).
* When a metric is mathematically undefined (zero std, no drawdown, no
  trades), the function returns `None` rather than `nan` or 0. Callers
  decide how to render this.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import sqrt

import polars as pl

from tradeview.backtest.types import Trade

__all__ = [
    "DrawdownStats",
    "avg_loss",
    "avg_win",
    "calmar",
    "daily_equity",
    "drawdown_stats",
    "equity_returns",
    "max_drawdown",
    "profit_factor",
    "sharpe",
    "sortino",
    "win_rate",
]


# ─── equity / returns ───────────────────────────────────────────────────────


def equity_returns(curve: pl.DataFrame) -> pl.Series:
    """Simple per-step relative returns. Empty / single-row → empty Series."""
    if curve.height < 2:
        return pl.Series("returns", [], dtype=pl.Float64)
    eq = curve["equity"]
    prev = eq.shift(1)
    return ((eq - prev) / prev).slice(1)


def daily_equity(curve: pl.DataFrame, initial_equity: float) -> pl.DataFrame:
    """Last equity of each UTC day, preceded by the starting equity.

    Snapshot times are bar *close* times, so a snapshot at exactly 00:00
    belongs to the previous day.
    """
    if curve.height == 0:
        return curve
    daily = (
        curve.group_by(
            (pl.col("time") - pl.duration(microseconds=1)).dt.date().alias("day"),
            maintain_order=True,
        )
        .agg(pl.col("time").last(), pl.col("equity").last())
        .select("time", "equity")
    )
    start = pl.DataFrame(
        {"time": [curve["time"][0]], "equity": [float(initial_equity)]}, schema=daily.schema
    )
    return pl.concat([start, daily])


def _stdev_sample(values: Sequence[float]) -> float | None:
    """Sample standard deviation (ddof=1). Returns None if undefined."""
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return sqrt(var)


# ─── Sharpe ─────────────────────────────────────────────────────────────────


def sharpe(
    curve: pl.DataFrame,
    *,
    risk_free_rate: float = 0.0,
    periods_per_year: int = 252,
) -> float | None:
    """Annualised Sharpe ratio: `(mean(R) - rf) / std(R) * sqrt(periods_per_year)`.

    Returns None when the return series has zero std (flat equity) or fewer
    than 2 returns.
    """
    rs = equity_returns(curve).to_list()
    if len(rs) < 2:
        return None
    std = _stdev_sample(rs)
    if std is None or std == 0:
        return None
    mean_r = sum(rs) / len(rs)
    return float((mean_r - risk_free_rate) / std * sqrt(periods_per_year))


# ─── Sortino ────────────────────────────────────────────────────────────────


def sortino(
    curve: pl.DataFrame,
    *,
    risk_free_rate: float = 0.0,
    periods_per_year: int = 252,
) -> float | None:
    """Sortino ratio: like Sharpe but the denominator uses only downside
    deviation (returns < `risk_free_rate`)."""
    rs = equity_returns(curve).to_list()
    if len(rs) < 2:
        return None
    downside = [r - risk_free_rate for r in rs if r < risk_free_rate]
    if not downside:
        return None
    n = len(rs)
    downside_var = sum(d**2 for d in downside) / (n - 1)
    if downside_var == 0:
        return None
    downside_std = sqrt(downside_var)
    mean_r = sum(rs) / n
    return float((mean_r - risk_free_rate) / downside_std * sqrt(periods_per_year))


# ─── Drawdown ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DrawdownStats:
    max_drawdown: float
    """Max DD as a fraction in [0, 1]."""
    peak_time: datetime | None
    trough_time: datetime | None
    recovery_time: datetime | None
    """First time equity ≥ the peak again. None if never recovered."""
    duration_seconds: float
    """From peak to recovery (or to end of series if unrecovered). 0 if no DD."""


def max_drawdown(curve: pl.DataFrame) -> float:
    """Max drawdown as a fraction. Returns 0.0 for monotonically non-decreasing
    equity (or empty curve)."""
    if curve.height < 2:
        return 0.0
    eq = curve["equity"].to_list()
    running_peak = eq[0]
    max_dd = 0.0
    for v in eq[1:]:
        if v > running_peak:
            running_peak = v
        else:
            dd = (running_peak - v) / running_peak
            max_dd = max(max_dd, dd)
    return max_dd


def drawdown_stats(curve: pl.DataFrame) -> DrawdownStats:
    """Compute max DD + peak / trough / recovery times + duration.

    Definitions:
    * Peak is the high-water mark reached before the worst drawdown.
    * Trough is the lowest equity point during that drawdown.
    * Recovery is the first time equity ≥ peak again. None if not reached.
    """
    if curve.height < 2:
        return DrawdownStats(0.0, None, None, None, 0.0)

    eq = curve["equity"].to_list()
    times = curve["time"].to_list()

    running_peak = eq[0]
    running_peak_idx = 0
    max_dd = 0.0
    peak_idx_for_max = 0
    trough_idx_for_max = 0
    for i in range(1, len(eq)):
        if eq[i] > running_peak:
            running_peak = eq[i]
            running_peak_idx = i
        else:
            dd = (running_peak - eq[i]) / running_peak
            if dd > max_dd:
                max_dd = dd
                peak_idx_for_max = running_peak_idx
                trough_idx_for_max = i

    if max_dd == 0.0:
        return DrawdownStats(0.0, None, None, None, 0.0)

    peak_value = eq[peak_idx_for_max]
    recovery_idx: int | None = None
    for i in range(trough_idx_for_max + 1, len(eq)):
        if eq[i] >= peak_value:
            recovery_idx = i
            break

    end_idx = recovery_idx if recovery_idx is not None else len(eq) - 1
    duration = (times[end_idx] - times[peak_idx_for_max]).total_seconds()

    return DrawdownStats(
        max_drawdown=max_dd,
        peak_time=times[peak_idx_for_max],
        trough_time=times[trough_idx_for_max],
        recovery_time=times[recovery_idx] if recovery_idx is not None else None,
        duration_seconds=duration,
    )


# ─── Calmar ─────────────────────────────────────────────────────────────────


def calmar(
    curve: pl.DataFrame,
    *,
    periods_per_year: int = 252,
    drawdown_curve: pl.DataFrame | None = None,
) -> float | None:
    """Calmar ratio: annualised return / max drawdown.

    Returns None when max drawdown is zero (undefined).
    """
    if curve.height < 2:
        return None
    dd = max_drawdown(curve if drawdown_curve is None else drawdown_curve)
    if dd == 0:
        return None
    start_eq = float(curve["equity"][0])
    end_eq = float(curve["equity"][-1])
    total_return = (end_eq - start_eq) / start_eq
    n_periods = curve.height - 1
    annualised_return = total_return * periods_per_year / n_periods
    return annualised_return / dd


# ─── Trade stats ────────────────────────────────────────────────────────────


def win_rate(trades: Sequence[Trade]) -> float | None:
    if not trades:
        return None
    wins = sum(1 for t in trades if t.is_winner)
    return wins / len(trades)


def profit_factor(trades: Sequence[Trade]) -> float | None:
    """Sum of winners / |sum of losers|. `+inf` if no losers, `0.0` if no
    winners. None if there are no trades at all."""
    if not trades:
        return None
    gross_win = sum(t.net_pnl for t in trades if t.net_pnl > 0)
    gross_loss = sum(t.net_pnl for t in trades if t.net_pnl < 0)
    if gross_loss == 0:
        return float("inf") if gross_win > 0 else 0.0
    return gross_win / abs(gross_loss)


def avg_win(trades: Sequence[Trade]) -> float | None:
    winners = [t.net_pnl for t in trades if t.net_pnl > 0]
    if not winners:
        return None
    return sum(winners) / len(winners)


def avg_loss(trades: Sequence[Trade]) -> float | None:
    losers = [t.net_pnl for t in trades if t.net_pnl < 0]
    if not losers:
        return None
    return sum(losers) / len(losers)
