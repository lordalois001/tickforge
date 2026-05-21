"""Tests for `tradeview.optimization.objective`."""

from __future__ import annotations

import pytest

from tradeview.optimization.objective import (
    CalmarObjective,
    MetricObjective,
    NegativeMaxDrawdownObjective,
    Objective,
    ProfitFactorObjective,
    SharpeObjective,
    TotalPnLObjective,
    build_objective,
)

# ─── protocol conformance ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "obj",
    [
        SharpeObjective(),
        CalmarObjective(),
        ProfitFactorObjective(),
        TotalPnLObjective(),
        NegativeMaxDrawdownObjective(),
        MetricObjective("sharpe"),
    ],
)
def test_each_builtin_satisfies_objective_protocol(obj: object) -> None:
    assert isinstance(obj, Objective)
    assert obj.name


# ─── single-metric lookups ──────────────────────────────────────────────────


def test_sharpe_objective_reads_sharpe_metric() -> None:
    assert SharpeObjective()({"sharpe": 1.5}) == 1.5


def test_sharpe_objective_returns_none_when_missing() -> None:
    assert SharpeObjective()({}) is None
    assert SharpeObjective()({"sharpe": None}) is None


def test_calmar_objective_reads_calmar_metric() -> None:
    assert CalmarObjective()({"calmar": 2.1}) == pytest.approx(2.1)


def test_profit_factor_objective_reads_profit_factor() -> None:
    assert ProfitFactorObjective()({"profit_factor": 1.8}) == pytest.approx(1.8)


def test_profit_factor_none_when_no_losses() -> None:
    """`metrics["profit_factor"]=None` means no losing trades yet; we want
    the optimizer to treat this as inadmissible rather than as `+inf`."""
    assert ProfitFactorObjective()({"profit_factor": None}) is None


# ─── derived objectives ─────────────────────────────────────────────────────


def test_total_pnl_objective_subtracts_initial_cash() -> None:
    obj = TotalPnLObjective(initial_cash=100_000.0)
    assert obj({"final_cash": 112_500.0}) == pytest.approx(12_500.0)


def test_total_pnl_objective_handles_loss() -> None:
    obj = TotalPnLObjective(initial_cash=100_000.0)
    assert obj({"final_cash": 95_000.0}) == pytest.approx(-5_000.0)


def test_total_pnl_objective_none_when_final_cash_missing() -> None:
    assert TotalPnLObjective()({}) is None


def test_negative_max_drawdown_inverts_sign() -> None:
    # max_drawdown is positive by convention; we return its negation so
    # "smaller drawdown" = "higher objective".
    obj = NegativeMaxDrawdownObjective()
    assert obj({"max_drawdown": 0.15}) == pytest.approx(-0.15)
    assert obj({"max_drawdown": 0.05}) == pytest.approx(-0.05)
    # Less drawdown → higher objective.
    assert obj({"max_drawdown": 0.05}) > obj({"max_drawdown": 0.15})  # type: ignore[operator]


def test_negative_max_drawdown_none_when_missing() -> None:
    assert NegativeMaxDrawdownObjective()({}) is None


# ─── generic MetricObjective ────────────────────────────────────────────────


def test_metric_objective_picks_arbitrary_key() -> None:
    assert MetricObjective("win_rate")({"win_rate": 0.65}) == pytest.approx(0.65)


def test_metric_objective_default_name_mirrors_key() -> None:
    assert MetricObjective("win_rate").name == "win_rate"


def test_metric_objective_explicit_name_wins() -> None:
    assert MetricObjective("win_rate", name="custom").name == "custom"


# ─── build_objective dispatcher ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "expected_cls"),
    [
        ("sharpe", SharpeObjective),
        ("calmar", CalmarObjective),
        ("profit_factor", ProfitFactorObjective),
        ("total_pnl", TotalPnLObjective),
        ("neg_max_drawdown", NegativeMaxDrawdownObjective),
    ],
)
def test_build_objective_returns_named_builtin(name: str, expected_cls: type[Objective]) -> None:
    obj = build_objective(name)
    assert isinstance(obj, expected_cls)
    assert obj.name == name


def test_build_objective_unknown_lists_available() -> None:
    with pytest.raises(KeyError, match="sharpe"):
        build_objective("not_a_thing")
