"""Optimizer objectives.

An `Objective` reduces a `BacktestResult.metrics` dict to a single float
that the optimizer maximises. All built-in objectives return *higher is
better*: minimisation goals (e.g. drawdown) are expressed as negations.

When a metric isn't computable (no trades → no profit factor, flat
equity → no Sharpe), the metrics dict carries `None` and the objective
returns `None`. The optimizer treats `None` trials as inadmissible —
they're persisted with `status="completed"` but never selected as the
best, and they don't feed Optuna's TPE sampler.

The protocol-shaped API (`__call__` + `name`) keeps user code free to
define a custom objective as a plain function with a `name` attribute,
or as a subclass — both are accepted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

__all__ = [
    "CalmarObjective",
    "MetricObjective",
    "NegativeMaxDrawdownObjective",
    "Objective",
    "ProfitFactorObjective",
    "SharpeObjective",
    "TotalPnLObjective",
    "build_objective",
]


@runtime_checkable
class Objective(Protocol):
    """An optimizer objective.

    `name` is used as the column header in result tables and the
    persisted `optimizer_runs.objective` field. `__call__` reads a
    metrics-mapping and returns a comparable float (higher = better) or
    `None` when the metric is undefined for this trial.

    `name` is declared as a property so that frozen dataclasses (which
    expose attributes read-only) satisfy the protocol; user code that
    sets `name` as a plain attribute does too.
    """

    @property
    def name(self) -> str: ...

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None: ...


@dataclass(frozen=True, slots=True)
class MetricObjective:
    """Picks a single metric out of the metrics dict. The metric is
    expected to be already in the "higher = better" orientation."""

    metric_key: str
    name: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            # `dataclass(frozen=True)` requires `object.__setattr__` to
            # initialise a derived default. Mirror the metric key so the
            # default name is sensible without forcing every caller to
            # pass one.
            object.__setattr__(self, "name", self.metric_key)

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None:
        return metrics.get(self.metric_key)


@dataclass(frozen=True, slots=True)
class SharpeObjective:
    name: str = "sharpe"

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None:
        return metrics.get("sharpe")


@dataclass(frozen=True, slots=True)
class CalmarObjective:
    name: str = "calmar"

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None:
        return metrics.get("calmar")


@dataclass(frozen=True, slots=True)
class ProfitFactorObjective:
    """Profit factor = sum(wins) / |sum(losses)|. Higher is better.

    `metrics["profit_factor"]` is `None` when there are no losing trades;
    we surface that as `None` rather than `+inf` so the optimizer treats
    "no losers yet" as inadmissible instead of an automatic best.
    """

    name: str = "profit_factor"

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None:
        return metrics.get("profit_factor")


@dataclass(frozen=True, slots=True)
class TotalPnLObjective:
    """Total realized + unrealized P&L over the run.

    Derived from the engine-provided `final_cash` if available. Strategies
    are flattened at the end (`close_open_positions_at_end=True`) for the
    canonical comparison; with positions left open, prefer Sharpe or
    Calmar which look at the path, not just the endpoint.
    """

    name: str = "total_pnl"
    initial_cash: float = 100_000.0

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None:
        final = metrics.get("final_cash")
        if final is None:
            return None
        return float(final) - self.initial_cash


@dataclass(frozen=True, slots=True)
class NegativeMaxDrawdownObjective:
    """Higher (i.e. less negative) is better — drawdown is positive by
    convention, so we return its negation.

    Sole purpose: let a user say "minimise drawdown" without inverting
    the optimizer's max-loop.
    """

    name: str = "neg_max_drawdown"

    def __call__(self, metrics: Mapping[str, float | None]) -> float | None:
        dd = metrics.get("max_drawdown")
        if dd is None:
            return None
        return -float(dd)


def _factory(cls: type) -> Callable[[], Objective]:
    """Wrap a concrete-class constructor as a `Callable[[], Objective]`.

    Direct `type[Objective]` upsets mypy under `--strict` due to Protocol
    covariance vs. concrete dataclass subclasses; the factory indirection
    avoids that without losing static type-safety at the call site.
    """

    def make() -> Objective:
        return cls()  # type: ignore[no-any-return]

    return make


_BUILTINS: dict[str, Callable[[], Objective]] = {
    "sharpe": _factory(SharpeObjective),
    "calmar": _factory(CalmarObjective),
    "profit_factor": _factory(ProfitFactorObjective),
    "total_pnl": _factory(TotalPnLObjective),
    "neg_max_drawdown": _factory(NegativeMaxDrawdownObjective),
}


def build_objective(name: str) -> Objective:
    """Resolve a built-in objective by name.

    Used by the CLI and the persistence layer (`optimizer_runs.objective`
    is a TEXT column; we reconstruct the Objective when resuming a run).
    Unknown names raise `KeyError` with the available names listed.
    """
    if name not in _BUILTINS:
        available = ", ".join(sorted(_BUILTINS))
        raise KeyError(f"Unknown objective {name!r}. Built-ins: {available}")
    return _BUILTINS[name]()
