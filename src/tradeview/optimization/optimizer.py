"""`Optimizer` ABC + three built-in implementations.

The optimizer is the "what params to try next" engine. It does not run
backtests — that's `OptimizerRunner`'s job. The optimizer's contract is
tiny:

* `next_trial() -> dict[str, Any] | None` — produce a param dict, or
  `None` when the search is exhausted.
* `record(trial_number, objective_value)` — feed the result back so
  the optimizer can adapt (Bayesian uses this; Grid + Random ignore).

This split lets `OptimizerRunner` orchestrate parallelism, persistence,
and caching without knowing whether the trials come from a grid sweep,
a random sample, or an Optuna TPE study.

Implementations:

* `GridSearchOptimizer` — exhaustive cartesian sweep via
  `SearchSpace.enumerate()`. Order is deterministic.
* `RandomSearchOptimizer` — uniform sampling via `SearchSpace.sample(rng)`.
  Deterministic for a given seed. Bounded by `n_trials`.
* `BayesianOptimizer` — wraps an Optuna `Study`. The study uses an
  in-memory SQLite for persistence so it survives a process restart
  inside the same run (we persist the study URL on the optimizer
  instance; the user-visible persistence layer remains
  `optimizer_trials` in TimescaleDB).
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import optuna

    from tradeview.optimization.search_space import SearchSpace

__all__ = [
    "BayesianOptimizer",
    "GridSearchOptimizer",
    "Optimizer",
    "RandomSearchOptimizer",
]


class Optimizer(ABC):
    """Abstract optimizer.

    Subclasses produce trials in a `next_trial()` loop; the runner
    feeds outcomes back via `record(trial_number, value)`. `value` is
    the objective output (higher = better). `None` signals an
    inadmissible trial (undefined metric); a sensible optimizer ignores
    these in its acquisition function.
    """

    method: str = ""
    """Short name persisted in `optimizer_runs.method` (e.g. 'grid')."""

    space: SearchSpace
    n_trials: int | None
    """Maximum number of trials to produce. `None` = exhaust the space
    (Grid only; Random and Bayesian need a finite budget)."""

    @abstractmethod
    def next_trial(self) -> dict[str, Any] | None:
        """Produce the next params dict, or `None` when done."""

    def record(self, trial_number: int, value: float | None) -> None:  # noqa: B027
        """Default: ignore. Grid and Random don't adapt; Bayesian overrides."""

    def trials_done(self) -> int:
        """How many `next_trial()` calls have returned a real param dict."""
        return self._trials_done

    _trials_done: int = 0

    def _bump_done(self) -> None:
        # Subclasses call this when emitting a trial; centralises the
        # bookkeeping so `trials_done()` is always consistent.
        self._trials_done += 1


# ─── grid ────────────────────────────────────────────────────────────────────


class GridSearchOptimizer(Optimizer):
    """Exhaust the cartesian product of the search space.

    Trial order is `SearchSpace.enumerate()`'s lexicographic order
    (first param varies slowest), so reruns produce identical trial
    sequences if the search space is the same.
    """

    method = "grid"

    def __init__(self, space: SearchSpace) -> None:
        self.space = space
        self.n_trials = space.size()
        self._iterator = iter(space.enumerate())

    def next_trial(self) -> dict[str, Any] | None:
        try:
            params = next(self._iterator)
        except StopIteration:
            return None
        self._bump_done()
        return params


# ─── random ──────────────────────────────────────────────────────────────────


class RandomSearchOptimizer(Optimizer):
    """Uniform random sampling over the search space.

    Deterministic for a given `seed`. Float ranges respect `log=True`.
    Trials beyond `n_trials` return `None`.
    """

    method = "random"

    def __init__(self, space: SearchSpace, *, n_trials: int, seed: int | None = None) -> None:
        if n_trials <= 0:
            raise ValueError(f"RandomSearchOptimizer: n_trials must be > 0, got {n_trials}")
        self.space = space
        self.n_trials = n_trials
        self._rng = random.Random(seed)

    def next_trial(self) -> dict[str, Any] | None:
        if self._trials_done >= (self.n_trials or 0):
            return None
        params = self.space.sample(self._rng)
        self._bump_done()
        return params


# ─── bayesian (Optuna) ───────────────────────────────────────────────────────


class BayesianOptimizer(Optimizer):
    """TPE-based optimizer wrapping an `optuna.Study`.

    Optuna is the established choice and handles mixed
    int/float/categorical spaces robustly. The study runs with TPE on
    an in-memory storage by default — the user-visible persistence
    layer remains `optimizer_trials` in TimescaleDB, so the optimizer
    instance is throwaway across runs.

    Pass `storage` to use Optuna's SQLite (e.g. for the optional
    optuna-dashboard embed); leave `None` for in-memory.

    `record()` is the synchronisation point with the runner: we hold
    the open Optuna trials in a dict keyed by the same `trial_number`
    the runner uses, then call `study.tell` when the value arrives.
    """

    method = "bayesian"

    def __init__(
        self,
        space: SearchSpace,
        *,
        n_trials: int,
        seed: int | None = None,
        storage: str | None = None,
        study_name: str | None = None,
    ) -> None:
        if n_trials <= 0:
            raise ValueError(f"BayesianOptimizer: n_trials must be > 0, got {n_trials}")
        # Lazy import keeps the runtime dep optional for users who only
        # use grid / random search.
        import optuna  # noqa: PLC0415

        self.space = space
        self.n_trials = n_trials
        self._study: optuna.Study = optuna.create_study(
            direction="maximize",
            sampler=optuna.samplers.TPESampler(seed=seed),
            storage=storage,
            study_name=study_name,
            load_if_exists=storage is not None,
        )
        self._open_trials: dict[int, optuna.trial.Trial] = {}

    def next_trial(self) -> dict[str, Any] | None:
        if self._trials_done >= (self.n_trials or 0):
            return None
        otrial = self._study.ask()
        params = self.space.suggest(otrial)
        # Map runner-side trial_number to Optuna trial. The runner uses
        # `self._trials_done` BEFORE the bump as its trial_number (0-based),
        # so we key the dict by that value too — record() consumes it.
        self._open_trials[self._trials_done] = otrial
        self._bump_done()
        return params

    def record(self, trial_number: int, value: float | None) -> None:
        import optuna  # noqa: PLC0415

        otrial = self._open_trials.pop(trial_number, None)
        if otrial is None:
            # The runner may record a trial number we never asked about
            # (cached-trial path). Silently skip; Optuna can't use that
            # information without a matching ask().
            return
        if value is None:
            # Optuna requires a numeric value to tell(); we mark it as
            # pruned to keep the trial in the history but exclude it from
            # the TPE model.
            self._study.tell(otrial, state=optuna.trial.TrialState.PRUNED)
            return
        self._study.tell(otrial, value)

    @property
    def study(self) -> optuna.Study:
        """The underlying Optuna study. Mostly useful for the optional
        `optuna-dashboard` embed in the GUI."""
        return self._study
