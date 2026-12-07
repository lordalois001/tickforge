"""Optimizer search space.

A `SearchSpace` describes which parameters of a `Strategy` the optimizer
explores and what range each one covers. It can be constructed:

* implicitly from the strategy's declared `Param` descriptors
  (`SearchSpace.from_strategy(cls)`), or
* explicitly by passing per-parameter ranges that tighten or
  re-step the descriptor's own range.

Three optimizer hand-off methods:

* `enumerate()` — yields every grid point. Requires every range to be
  discrete (`IntRange` with finite step / `CategoricalChoices` /
  `FloatRange` with a non-None step). Used by `GridSearchOptimizer`.
* `sample(rng)` — produces one uniformly-sampled param dict per call.
  Used by `RandomSearchOptimizer`. Float ranges respect `log=True`.
* `suggest(trial)` — feeds an Optuna `trial.suggest_*` per param. Used
  by `BayesianOptimizer`.

The shape choice was deliberate — we avoid declaring an enum of
`SearchKind` because each optimizer subclass already encodes which
method it needs. A single class with three call sites is simpler than
three subspace types kept in lockstep.

Range validation runs at SearchSpace construction time: the override
range must lie within the descriptor's own (low, high) so an optimizer
trial can never produce a value the strategy descriptor would reject.
The narrow-range case ("descriptor allows 5..200 but I want to explore
20..50 only") is the primary intended use.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from tickforge.optimization.params import (
    CategoricalParam,
    FloatParam,
    IntParam,
    Param,
)

if TYPE_CHECKING:
    import optuna

    from tickforge.strategy.base import Strategy

__all__ = [
    "CategoricalChoices",
    "FloatRange",
    "IntRange",
    "SearchSpace",
]


# ─── range types ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class IntRange:
    """Inclusive [low, high] sweep with a fixed step."""

    low: int
    high: int
    step: int = 1

    def __post_init__(self) -> None:
        if self.low > self.high:
            raise ValueError(f"IntRange: low ({self.low}) > high ({self.high})")
        if self.step <= 0:
            raise ValueError(f"IntRange: step must be > 0, got {self.step}")

    def values(self) -> list[int]:
        return list(range(self.low, self.high + 1, self.step))

    def size(self) -> int:
        return (self.high - self.low) // self.step + 1


@dataclass(frozen=True, slots=True)
class FloatRange:
    """[low, high] sweep.

    * `step=None` — continuous range. Valid for random and bayesian
      sampling; invalid for grid enumeration (no finite enumeration).
    * `step` set — discrete grid. Inclusive of both ends if they line up;
      partial last step is included up to the high cap.
    * `log=True` — sampler hint: random and bayesian sample in log-space.
      Grid enumeration still iterates linearly (a logarithmic grid is
      uncommon and would surprise users).
    """

    low: float
    high: float
    step: float | None = None
    log: bool = False

    def __post_init__(self) -> None:
        if self.low > self.high:
            raise ValueError(f"FloatRange: low ({self.low}) > high ({self.high})")
        if self.step is not None and self.step <= 0:
            raise ValueError(f"FloatRange: step must be > 0 or None, got {self.step}")
        if self.log and self.low <= 0:
            raise ValueError("FloatRange: log=True requires low > 0")

    def values(self) -> list[float]:
        if self.step is None:
            raise ValueError(
                "FloatRange: cannot enumerate values without a step; "
                "use sample() or suggest() instead"
            )
        vals: list[float] = []
        # Use multiplicative rebuild rather than incremental sum to avoid
        # accumulating floating-point error across long sweeps.
        n = math.floor((self.high - self.low) / self.step) + 1
        for i in range(n):
            v = self.low + i * self.step
            if v > self.high + 1e-12:
                break
            vals.append(round(v, 12))
        return vals

    def size(self) -> int | None:
        if self.step is None:
            return None
        return len(self.values())


@dataclass(frozen=True, slots=True)
class CategoricalChoices:
    """A fixed set of discrete choices, in declared order."""

    choices: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.choices:
            raise ValueError("CategoricalChoices: choices must not be empty")

    def values(self) -> list[Any]:
        return list(self.choices)

    def size(self) -> int:
        return len(self.choices)


Range = IntRange | FloatRange | CategoricalChoices


# ─── search space ───────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SearchSpace:
    """Per-parameter ranges keyed by parameter name.

    Construct via `from_strategy(cls)` for the descriptor-defaults case,
    or pass `ranges` explicitly to override / narrow specific params.
    Params that exist on the strategy but aren't in `ranges` keep their
    descriptor default and stay constant across trials.
    """

    strategy_name: str
    ranges: Mapping[str, Range] = field(default_factory=dict)

    # Variant parameter names (those actually being optimized) in stable
    # declared order. Computed once per instance via `__post_init__`.
    param_order: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        if not self.ranges:
            object.__setattr__(self, "param_order", ())
            return
        object.__setattr__(self, "param_order", tuple(self.ranges.keys()))

    # ─── construction ───────────────────────────────────────────────────

    @classmethod
    def from_strategy(
        cls,
        strategy_cls: type[Strategy],
        *,
        only: Sequence[str] | None = None,
        overrides: Mapping[str, Range] | None = None,
    ) -> SearchSpace:
        """Build a `SearchSpace` from `strategy_cls.parameters()`.

        * `only` — if provided, restrict the search to these param names.
        * `overrides` — replace the auto-derived range for the named
          params. Each override is validated against the descriptor's
          declared (low, high) so the optimizer can never produce a value
          the descriptor would reject in `Param.validate`.
        """
        params = strategy_cls.parameters()
        chosen_names = list(only) if only is not None else list(params.keys())
        ranges: dict[str, Range] = {}
        for name in chosen_names:
            if name not in params:
                raise KeyError(
                    f"SearchSpace: parameter {name!r} not declared on "
                    f"{strategy_cls.__name__}. Available: {sorted(params)}"
                )
            descriptor = params[name]
            if overrides and name in overrides:
                rng = overrides[name]
                _validate_range_against_descriptor(name, rng, descriptor)
            else:
                rng = _range_from_descriptor(descriptor)
            ranges[name] = rng
        return cls(strategy_name=strategy_cls.__name__, ranges=ranges)

    # ─── enumeration / sampling ─────────────────────────────────────────

    def size(self) -> int | None:
        """Total grid points if every range is discrete; `None` otherwise."""
        total = 1
        for rng in self.ranges.values():
            s = rng.size()
            if s is None:
                return None
            total *= s
        return total

    def enumerate(self) -> Iterator[dict[str, Any]]:
        """Yield every grid point as a `{name: value}` dict.

        Ordering is lexicographic across parameters in declared order —
        first param varies slowest. Raises `ValueError` if any range is
        not discrete (continuous `FloatRange` without `step`).
        """
        names = list(self.param_order)
        per_name_values: list[list[Any]] = []
        for name in names:
            rng = self.ranges[name]
            if isinstance(rng, FloatRange) and rng.step is None:
                raise ValueError(
                    f"SearchSpace.enumerate: parameter {name!r} has a continuous "
                    f"FloatRange (no step); grid enumeration is not possible"
                )
            per_name_values.append(rng.values())
        yield from _cartesian(names, per_name_values, {}, 0)

    def sample(self, rng: random.Random) -> dict[str, Any]:
        """Produce one uniformly-sampled param dict."""
        out: dict[str, Any] = {}
        for name in self.param_order:
            r = self.ranges[name]
            if isinstance(r, IntRange):
                # Step-aligned: pick an index then map back.
                idx = rng.randint(0, r.size() - 1)
                out[name] = r.low + idx * r.step
            elif isinstance(r, FloatRange):
                if r.log:
                    lo = math.log(r.low)
                    hi = math.log(r.high)
                    out[name] = math.exp(rng.uniform(lo, hi))
                else:
                    out[name] = rng.uniform(r.low, r.high)
                if r.step is not None:
                    # Snap to step grid so persistence + cache keys are stable.
                    out[name] = _snap_to_step(out[name], r)
            elif isinstance(r, CategoricalChoices):
                out[name] = rng.choice(r.values())
        return out

    def suggest(self, trial: optuna.Trial) -> dict[str, Any]:
        """Feed Optuna `trial.suggest_*` per parameter."""
        out: dict[str, Any] = {}
        for name in self.param_order:
            r = self.ranges[name]
            if isinstance(r, IntRange):
                out[name] = trial.suggest_int(name, r.low, r.high, step=r.step)
            elif isinstance(r, FloatRange):
                if r.step is not None:
                    out[name] = trial.suggest_float(name, r.low, r.high, step=r.step, log=r.log)
                else:
                    out[name] = trial.suggest_float(name, r.low, r.high, log=r.log)
            elif isinstance(r, CategoricalChoices):
                out[name] = trial.suggest_categorical(name, list(r.choices))
        return out


# ─── internals ──────────────────────────────────────────────────────────────


def _range_from_descriptor(descriptor: Param[Any]) -> Range:
    if isinstance(descriptor, IntParam):
        return IntRange(low=descriptor.low, high=descriptor.high, step=descriptor.step)
    if isinstance(descriptor, FloatParam):
        return FloatRange(
            low=descriptor.low,
            high=descriptor.high,
            step=descriptor.step,
            log=descriptor.log,
        )
    if isinstance(descriptor, CategoricalParam):
        return CategoricalChoices(choices=descriptor.choices)
    raise TypeError(f"SearchSpace: unsupported parameter type {type(descriptor).__name__}")


def _validate_range_against_descriptor(name: str, rng: Range, descriptor: Param[Any]) -> None:
    if isinstance(descriptor, IntParam) and isinstance(rng, IntRange):
        if rng.low < descriptor.low or rng.high > descriptor.high:
            raise ValueError(
                f"SearchSpace[{name}]: override range [{rng.low}, {rng.high}] "
                f"exceeds descriptor range [{descriptor.low}, {descriptor.high}]"
            )
        return
    if isinstance(descriptor, FloatParam) and isinstance(rng, FloatRange):
        if rng.low < descriptor.low or rng.high > descriptor.high:
            raise ValueError(
                f"SearchSpace[{name}]: override range [{rng.low}, {rng.high}] "
                f"exceeds descriptor range [{descriptor.low}, {descriptor.high}]"
            )
        return
    if isinstance(descriptor, CategoricalParam) and isinstance(rng, CategoricalChoices):
        descriptor_set = set(descriptor.choices)
        unknown = [c for c in rng.choices if c not in descriptor_set]
        if unknown:
            raise ValueError(
                f"SearchSpace[{name}]: choices {unknown!r} not declared on the "
                f"descriptor (allowed: {sorted(descriptor.choices, key=str)})"
            )
        return
    raise TypeError(
        f"SearchSpace[{name}]: override type {type(rng).__name__} does not match "
        f"descriptor type {type(descriptor).__name__}"
    )


def _snap_to_step(value: float, r: FloatRange) -> float:
    assert r.step is not None  # checked by caller
    steps = round((value - r.low) / r.step)
    snapped = r.low + steps * r.step
    if snapped < r.low:
        return r.low
    if snapped > r.high:
        return r.high
    return round(snapped, 12)


def _cartesian(
    names: list[str],
    per_name_values: list[list[Any]],
    accum: dict[str, Any],
    depth: int,
) -> Iterator[dict[str, Any]]:
    if depth == len(names):
        yield dict(accum)
        return
    name = names[depth]
    for value in per_name_values[depth]:
        accum[name] = value
        yield from _cartesian(names, per_name_values, accum, depth + 1)
        del accum[name]
