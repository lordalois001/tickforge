"""Tests for `tickforge.optimization.search_space`."""

from __future__ import annotations

import math
import random

import pytest

from tickforge.optimization.params import CategoricalParam, FloatParam, IntParam
from tickforge.optimization.search_space import (
    CategoricalChoices,
    FloatRange,
    IntRange,
    SearchSpace,
)
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext


class _S(Strategy):
    version = "0.1.0"
    fast = IntParam(default=20, low=5, high=200, step=5)
    threshold = FloatParam(default=0.5, low=0.0, high=1.0, step=0.1)
    direction = CategoricalParam(default="long_only", choices=("long_only", "short_only", "both"))

    def on_bar(self, ctx: StrategyContext, bar: object) -> None:
        pass


# ─── range types ────────────────────────────────────────────────────────────


def test_int_range_values_inclusive() -> None:
    assert IntRange(5, 15, 5).values() == [5, 10, 15]


def test_int_range_rejects_inverted_bounds() -> None:
    with pytest.raises(ValueError, match=r"low.*>.*high"):
        IntRange(20, 5)


def test_int_range_rejects_zero_step() -> None:
    with pytest.raises(ValueError, match="step"):
        IntRange(0, 10, step=0)


def test_float_range_values_with_step() -> None:
    vs = FloatRange(0.0, 1.0, step=0.25).values()
    assert vs == pytest.approx([0.0, 0.25, 0.5, 0.75, 1.0])


def test_float_range_continuous_cannot_enumerate() -> None:
    with pytest.raises(ValueError, match="step"):
        FloatRange(0.0, 1.0).values()


def test_float_range_log_requires_positive_low() -> None:
    with pytest.raises(ValueError, match="log=True"):
        FloatRange(0.0, 1.0, log=True)


def test_categorical_choices_rejects_empty() -> None:
    with pytest.raises(ValueError, match="not be empty"):
        CategoricalChoices(())


# ─── construction from strategy ─────────────────────────────────────────────


def test_from_strategy_picks_up_all_param_descriptors() -> None:
    space = SearchSpace.from_strategy(_S)
    assert set(space.ranges) == {"fast", "threshold", "direction"}
    assert isinstance(space.ranges["fast"], IntRange)
    assert isinstance(space.ranges["threshold"], FloatRange)
    assert isinstance(space.ranges["direction"], CategoricalChoices)


def test_from_strategy_only_filters_param_set() -> None:
    space = SearchSpace.from_strategy(_S, only=["fast"])
    assert set(space.ranges) == {"fast"}


def test_from_strategy_only_unknown_param_raises() -> None:
    with pytest.raises(KeyError, match="not declared"):
        SearchSpace.from_strategy(_S, only=["nonexistent"])


def test_from_strategy_override_inside_descriptor_range_ok() -> None:
    space = SearchSpace.from_strategy(_S, overrides={"fast": IntRange(low=10, high=30, step=5)})
    rng = space.ranges["fast"]
    assert isinstance(rng, IntRange)
    assert rng.low == 10
    assert rng.high == 30


def test_from_strategy_override_outside_descriptor_range_raises() -> None:
    with pytest.raises(ValueError, match="exceeds descriptor range"):
        SearchSpace.from_strategy(_S, overrides={"fast": IntRange(low=1, high=999)})


def test_from_strategy_override_wrong_type_raises() -> None:
    with pytest.raises(TypeError, match="does not match descriptor type"):
        SearchSpace.from_strategy(_S, overrides={"fast": FloatRange(low=10.0, high=30.0)})


def test_from_strategy_categorical_override_must_subset_descriptor() -> None:
    with pytest.raises(ValueError, match="not declared"):
        SearchSpace.from_strategy(
            _S, overrides={"direction": CategoricalChoices(("long_only", "unknown_dir"))}
        )


# ─── enumeration ────────────────────────────────────────────────────────────


def test_enumerate_produces_cartesian_product() -> None:
    space = SearchSpace.from_strategy(
        _S,
        overrides={
            "fast": IntRange(low=5, high=15, step=5),  # 3 values
            "threshold": FloatRange(low=0.0, high=0.5, step=0.5),  # 2 values
            "direction": CategoricalChoices(("long_only", "both")),  # 2 values
        },
    )
    points = list(space.enumerate())
    assert len(points) == 3 * 2 * 2
    # Check first and last to ensure stable ordering (first-param-slowest).
    assert points[0] == {"fast": 5, "threshold": 0.0, "direction": "long_only"}
    assert points[-1] == {"fast": 15, "threshold": 0.5, "direction": "both"}


def test_enumerate_continuous_float_raises() -> None:
    space = SearchSpace.from_strategy(
        _S,
        overrides={"threshold": FloatRange(low=0.0, high=1.0)},  # no step
    )
    with pytest.raises(ValueError, match="continuous"):
        list(space.enumerate())


def test_size_finite_for_discrete_space() -> None:
    space = SearchSpace.from_strategy(
        _S,
        overrides={
            "fast": IntRange(low=5, high=15, step=5),
            "threshold": FloatRange(low=0.0, high=0.5, step=0.5),
            "direction": CategoricalChoices(("long_only", "both")),
        },
    )
    assert space.size() == 12


def test_size_none_when_continuous_float() -> None:
    space = SearchSpace.from_strategy(_S, overrides={"threshold": FloatRange(low=0.0, high=1.0)})
    assert space.size() is None


# ─── sampling ───────────────────────────────────────────────────────────────


def test_sample_int_lands_on_step_grid() -> None:
    space = SearchSpace.from_strategy(_S, overrides={"fast": IntRange(5, 200, step=5)})
    rng = random.Random(42)
    for _ in range(50):
        s = space.sample(rng)
        assert (s["fast"] - 5) % 5 == 0
        assert 5 <= s["fast"] <= 200


def test_sample_float_continuous_within_bounds() -> None:
    space = SearchSpace.from_strategy(_S, overrides={"threshold": FloatRange(0.0, 1.0)})
    rng = random.Random(42)
    for _ in range(50):
        s = space.sample(rng)
        assert 0.0 <= s["threshold"] <= 1.0


def test_sample_float_stepped_snaps_to_grid() -> None:
    space = SearchSpace.from_strategy(_S, overrides={"threshold": FloatRange(0.0, 1.0, step=0.25)})
    rng = random.Random(42)
    for _ in range(50):
        s = space.sample(rng)
        # Step-snapped values lie on the 0.25 lattice.
        snap = round((s["threshold"] - 0.0) / 0.25)
        expected = round(snap * 0.25, 12)
        assert math.isclose(s["threshold"], expected, abs_tol=1e-9)


def test_sample_log_float_stays_positive() -> None:
    space = SearchSpace(
        strategy_name="X",
        ranges={"lr": FloatRange(1e-4, 1e-1, log=True)},
    )
    rng = random.Random(42)
    for _ in range(50):
        s = space.sample(rng)
        assert 1e-4 <= s["lr"] <= 1e-1


def test_sample_categorical_returns_only_declared_choices() -> None:
    space = SearchSpace.from_strategy(
        _S, overrides={"direction": CategoricalChoices(("long_only", "both"))}
    )
    rng = random.Random(42)
    seen = {space.sample(rng)["direction"] for _ in range(30)}
    assert seen <= {"long_only", "both"}


def test_sample_is_deterministic_for_seeded_rng() -> None:
    samples_a = [SearchSpace.from_strategy(_S).sample(random.Random(1)) for _ in range(3)]
    samples_b = [SearchSpace.from_strategy(_S).sample(random.Random(1)) for _ in range(3)]
    assert samples_a == samples_b


# ─── trivial empty space ────────────────────────────────────────────────────


def test_empty_search_space_enumerate_yields_nothing_meaningful() -> None:
    space = SearchSpace(strategy_name="X", ranges={})
    points = list(space.enumerate())
    # An empty space produces one "empty" config — a single trial with
    # all-default params. This matches the user-intuitive contract:
    # "no parameters to vary" still means one trial.
    assert points == [{}]
