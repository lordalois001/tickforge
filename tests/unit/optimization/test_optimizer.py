"""Tests for the Optimizer ABC + Grid / Random / Bayesian."""

from __future__ import annotations

import pytest

from tradeview.optimization.optimizer import (
    BayesianOptimizer,
    GridSearchOptimizer,
    RandomSearchOptimizer,
)
from tradeview.optimization.params import IntParam
from tradeview.optimization.search_space import IntRange, SearchSpace
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


class _S(Strategy):
    version = "0.1.0"
    fast = IntParam(default=5, low=1, high=20, step=1)
    slow = IntParam(default=10, low=1, high=20, step=1)

    def on_bar(self, ctx: StrategyContext, bar: object) -> None:
        pass


# ─── grid ───────────────────────────────────────────────────────────────────


def _small_space() -> SearchSpace:
    return SearchSpace.from_strategy(
        _S,
        overrides={
            "fast": IntRange(1, 3),  # 3 values
            "slow": IntRange(4, 5),  # 2 values
        },
    )


def test_grid_exhausts_full_product_then_returns_none() -> None:
    opt = GridSearchOptimizer(_small_space())
    seen: list[dict[str, object]] = []
    while (t := opt.next_trial()) is not None:
        seen.append(t)
    assert len(seen) == 6  # 3 * 2
    assert opt.next_trial() is None
    assert opt.trials_done() == 6


def test_grid_order_is_deterministic() -> None:
    # Two independent optimizers over the same space must emit the
    # identical trial sequence. `iter(callable, sentinel)` is unsafe
    # here — the callable would need to drain a SHARED optimizer for
    # the sentinel to ever fire; a fresh optimizer per call returns
    # the first trial forever and the iterator never terminates.
    opt_a = GridSearchOptimizer(_small_space())
    opt_b = GridSearchOptimizer(_small_space())
    seq_a = [opt_a.next_trial() for _ in range(6)]
    seq_b = [opt_b.next_trial() for _ in range(6)]
    assert seq_a == seq_b
    assert opt_a.next_trial() is None
    assert opt_b.next_trial() is None


def test_grid_record_is_a_noop() -> None:
    opt = GridSearchOptimizer(_small_space())
    opt.next_trial()
    opt.record(0, 1.5)  # must not raise
    opt.record(0, None)  # None value must not raise


# ─── random ─────────────────────────────────────────────────────────────────


def test_random_returns_none_after_n_trials() -> None:
    opt = RandomSearchOptimizer(_small_space(), n_trials=4, seed=1)
    for _ in range(4):
        assert opt.next_trial() is not None
    assert opt.next_trial() is None
    assert opt.trials_done() == 4


def test_random_deterministic_for_same_seed() -> None:
    # Two optimizers built with the same seed must emit the same sequence.
    # Both must drain their OWN optimizer — building a fresh one per
    # iteration would reset the RNG and return the first sample forever.
    opt_a = RandomSearchOptimizer(_small_space(), n_trials=5, seed=42)
    opt_b = RandomSearchOptimizer(_small_space(), n_trials=5, seed=42)
    a = [opt_a.next_trial() for _ in range(5)]
    b = [opt_b.next_trial() for _ in range(5)]
    assert a == b


def test_random_rejects_non_positive_n_trials() -> None:
    with pytest.raises(ValueError, match="n_trials"):
        RandomSearchOptimizer(_small_space(), n_trials=0)


# ─── bayesian ───────────────────────────────────────────────────────────────


def test_bayesian_produces_trials_and_returns_none_after_budget() -> None:
    opt = BayesianOptimizer(_small_space(), n_trials=5, seed=7)
    seen = []
    while (t := opt.next_trial()) is not None:
        opt.record(opt.trials_done() - 1, value=float(t["fast"] + t["slow"]))
        seen.append(t)
    assert len(seen) == 5


def test_bayesian_skips_none_value() -> None:
    """A `None` value (inadmissible trial) should be marked PRUNED in
    Optuna rather than crash the tell()."""
    opt = BayesianOptimizer(_small_space(), n_trials=3, seed=7)
    opt.next_trial()
    # Recording None must not raise.
    opt.record(0, value=None)


def test_bayesian_record_ignores_unknown_trial_number() -> None:
    opt = BayesianOptimizer(_small_space(), n_trials=2, seed=7)
    # Recording before any ask() — must not raise.
    opt.record(999, value=1.0)


def test_bayesian_rejects_non_positive_n_trials() -> None:
    with pytest.raises(ValueError, match="n_trials"):
        BayesianOptimizer(_small_space(), n_trials=0)


def test_bayesian_study_attribute_exposes_optuna_study() -> None:
    opt = BayesianOptimizer(_small_space(), n_trials=2, seed=7)
    import optuna  # noqa: PLC0415

    assert isinstance(opt.study, optuna.Study)
