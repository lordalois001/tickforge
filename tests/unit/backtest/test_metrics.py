"""Tests for `tradeview.backtest.metrics`.

Every metric is tested against a hand-calculated reference value. The
fixtures are simple by design — flat equity, monotonic line, sawtooth,
known win/lose trades — so a regression in a formula is immediately
visible.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from math import isclose, sqrt

import polars as pl
import pytest

from tradeview.backtest.metrics import (
    DrawdownStats,
    avg_loss,
    avg_win,
    calmar,
    drawdown_stats,
    equity_returns,
    max_drawdown,
    profit_factor,
    sharpe,
    sortino,
    win_rate,
)
from tradeview.backtest.types import Fill, OrderSide, Trade


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _curve(values: list[float]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "time": [_t(i) for i in range(len(values))],
            "equity": values,
        },
        schema={"time": pl.Datetime("us", "UTC"), "equity": pl.Float64()},
    )


def _trade(entry_price: float, exit_price: float, side: OrderSide = OrderSide.BUY) -> Trade:
    entry = Fill(
        order_id=1,
        time=_t(0),
        symbol="ES",
        side=side,
        qty=1,
        price=entry_price,
        commission=0.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(60),
        symbol="ES",
        side=OrderSide.SELL if side is OrderSide.BUY else OrderSide.BUY,
        qty=1,
        price=exit_price,
        commission=0.0,
        slippage=0.0,
    )
    return Trade(entry=entry, exit=exit_, qty=1, point_value=1.0)


# ─── equity_returns ─────────────────────────────────────────────────────────


def test_equity_returns_simple_relative_returns() -> None:
    curve = _curve([100.0, 110.0, 99.0])
    r = equity_returns(curve)
    # (110-100)/100 = 0.1; (99-110)/110 ≈ -0.1
    assert r.to_list() == pytest.approx([0.1, -0.1], rel=1e-6)


def test_equity_returns_empty_or_single_point_yields_empty() -> None:
    assert equity_returns(_curve([])).is_empty()
    assert equity_returns(_curve([100.0])).is_empty()


# ─── Sharpe ─────────────────────────────────────────────────────────────────


def test_sharpe_constant_equity_returns_none() -> None:
    """Zero std → undefined Sharpe; return None rather than divide-by-zero."""
    curve = _curve([100.0] * 10)
    assert sharpe(curve) is None


def test_sharpe_linear_growth_is_positive() -> None:
    """Linearly growing equity: positive Sharpe."""
    curve = _curve([100.0 + i * 1.0 for i in range(20)])
    s = sharpe(curve)
    assert s is not None
    assert s > 0


def test_sharpe_matches_hand_calculation() -> None:
    """Returns [+0.10, -0.05, +0.05, -0.05]: mean=0.0125, std≈0.069
    annualised by sqrt(periods_per_year)."""
    curve = _curve([100.0, 110.0, 104.5, 109.725, 104.23875])
    s = sharpe(curve, risk_free_rate=0.0, periods_per_year=252)
    assert s is not None
    rs = [0.1, -0.05, 0.05, -0.05]
    mean_r = sum(rs) / len(rs)
    var = sum((x - mean_r) ** 2 for x in rs) / (len(rs) - 1)  # ddof=1
    expected = (mean_r / sqrt(var)) * sqrt(252)
    assert isclose(s, expected, rel_tol=1e-6)


# ─── Sortino ────────────────────────────────────────────────────────────────


def test_sortino_no_downside_returns_none() -> None:
    """Only positive returns → no downside → undefined."""
    curve = _curve([100.0 + i for i in range(10)])
    assert sortino(curve) is None


def test_sortino_with_downside_is_finite() -> None:
    curve = _curve([100.0, 105.0, 102.0, 108.0, 105.0])
    s = sortino(curve)
    assert s is not None
    # Should be larger in magnitude than Sharpe for the same series because
    # downside std < total std.
    sr = sharpe(curve)
    assert sr is not None
    assert abs(s) > abs(sr)


# ─── max_drawdown ───────────────────────────────────────────────────────────


def test_max_drawdown_on_monotonic_growth_is_zero() -> None:
    curve = _curve([100.0, 105.0, 110.0, 115.0])
    dd = max_drawdown(curve)
    assert dd == 0.0


def test_max_drawdown_simple_peak_trough() -> None:
    curve = _curve([100.0, 120.0, 90.0, 110.0])
    # Peak 120, trough 90 → DD = (120-90)/120 = 0.25
    assert max_drawdown(curve) == pytest.approx(0.25)


def test_max_drawdown_picks_worst_of_multiple() -> None:
    """Two separate drawdowns: 0.1 then 0.4 → MAX = 0.4."""
    curve = _curve([100.0, 110.0, 99.0, 130.0, 78.0, 120.0])
    # Peak 110, trough 99 → 10% DD then recovers
    # Then peak 130, trough 78 → (130-78)/130 = 0.4 DD
    assert max_drawdown(curve) == pytest.approx(0.4)


# ─── drawdown_stats (peak/trough/duration) ─────────────────────────────────


def test_drawdown_stats_records_peak_trough_recovery_times() -> None:
    curve = _curve([100.0, 110.0, 90.0, 105.0, 115.0])
    # Peak at t=1 (110), trough at t=2 (90), recovery when equity ≥ 110 again at t=4 (115)
    stats = drawdown_stats(curve)
    assert isinstance(stats, DrawdownStats)
    assert stats.max_drawdown == pytest.approx((110 - 90) / 110)
    assert stats.peak_time == _t(1)
    assert stats.trough_time == _t(2)
    assert stats.recovery_time == _t(4)
    assert stats.duration_seconds == 3  # peak t=1 → recovery t=4


def test_drawdown_stats_unrecovered() -> None:
    """If equity never recovers to the peak, recovery_time is None and
    duration spans peak → end of series."""
    curve = _curve([100.0, 110.0, 90.0, 95.0])
    stats = drawdown_stats(curve)
    assert stats.recovery_time is None
    assert stats.duration_seconds == 2  # peak at t=1, end at t=3 → 2s


def test_drawdown_stats_no_drawdown() -> None:
    curve = _curve([100.0, 105.0, 110.0])
    stats = drawdown_stats(curve)
    assert stats.max_drawdown == 0.0
    assert stats.peak_time is None
    assert stats.trough_time is None


# ─── Calmar ─────────────────────────────────────────────────────────────────


def test_calmar_basic() -> None:
    """Calmar = annualised return / max drawdown.

    Equity from 100 to 110 over 10 seconds → cumulative return 10%.
    Annualised by 252 trading days * 86400 seconds ≈ 21.77M scale factor —
    way too large for a microsecond series. For the test we use a small
    `periods_per_year` so the math is tractable."""
    curve = _curve([100.0, 90.0, 110.0])
    # cumulative return = (110 - 100) / 100 = 0.1
    # max DD: peak 100, trough 90 → 0.1
    # periods_per_year=2: 2 returns observed, annualisation factor 2/2=1
    # Calmar = 0.1 / 0.1 = 1.0
    c = calmar(curve, periods_per_year=2)
    assert c is not None
    assert isclose(c, 1.0, rel_tol=1e-6)


def test_calmar_returns_none_when_no_drawdown() -> None:
    curve = _curve([100.0, 110.0, 120.0])
    assert calmar(curve) is None  # zero DD → undefined


# ─── trade-stats ────────────────────────────────────────────────────────────


def test_win_rate_basic() -> None:
    trades = [
        _trade(100.0, 110.0),  # win
        _trade(100.0, 105.0),  # win
        _trade(100.0, 95.0),  # loss
        _trade(100.0, 100.0),  # neither (excluded — gross_pnl == 0)
    ]
    # 2 wins / 3 non-zero trades — but conventional win_rate uses /N including zeros
    # We follow the simple definition: wins / total_trades (incl. zero pnl).
    assert win_rate(trades) == pytest.approx(2 / 4)


def test_win_rate_empty_returns_none() -> None:
    assert win_rate([]) is None


def test_profit_factor_basic() -> None:
    trades = [
        _trade(100.0, 110.0),  # +10
        _trade(100.0, 95.0),  # -5
        _trade(100.0, 108.0),  # +8
    ]
    # gross profit 18, gross loss 5 → PF = 3.6
    assert profit_factor(trades) == pytest.approx(18 / 5)


def test_profit_factor_no_losers_is_inf() -> None:
    trades = [_trade(100.0, 110.0)]
    pf = profit_factor(trades)
    assert pf == float("inf")


def test_profit_factor_no_winners_is_zero() -> None:
    trades = [_trade(100.0, 95.0)]
    assert profit_factor(trades) == 0.0


def test_profit_factor_empty_returns_none() -> None:
    assert profit_factor([]) is None


def test_avg_win_and_avg_loss() -> None:
    trades = [
        _trade(100.0, 110.0),  # +10
        _trade(100.0, 95.0),  # -5
        _trade(100.0, 102.0),  # +2
        _trade(100.0, 90.0),  # -10
    ]
    assert avg_win(trades) == pytest.approx(6.0)  # (10+2)/2
    assert avg_loss(trades) == pytest.approx(-7.5)  # (-5-10)/2


def test_avg_win_loss_empty_returns_none() -> None:
    assert avg_win([]) is None
    assert avg_loss([]) is None
