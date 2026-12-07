"""Tests for `tickforge.optimization.params`."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tickforge.optimization.params import (
    CategoricalParam,
    FloatParam,
    IntParam,
    Param,
)

# ─── Descriptor protocol ────────────────────────────────────────────────────


class _Host:
    fast = IntParam(default=20, low=5, high=200)
    slow = IntParam(default=50, low=10, high=400)
    threshold = FloatParam(default=0.5, low=0.0, high=1.0)
    mode = CategoricalParam(default="ema", choices=("sma", "ema", "wma"))


def test_class_level_access_returns_param_object() -> None:
    """`SomeStrategy.fast` returns the Param descriptor for introspection."""
    assert isinstance(_Host.fast, IntParam)
    assert isinstance(_Host.threshold, FloatParam)
    assert isinstance(_Host.mode, CategoricalParam)


def test_instance_level_access_returns_default_value() -> None:
    h = _Host()
    assert h.fast == 20
    assert h.slow == 50
    assert h.threshold == 0.5
    assert h.mode == "ema"


def test_instance_set_replaces_value() -> None:
    h = _Host()
    h.fast = 30
    assert h.fast == 30
    # Original default unchanged on the class
    assert isinstance(_Host.fast, IntParam)


def test_instance_set_invalid_value_raises() -> None:
    h = _Host()
    with pytest.raises(ValueError, match="out of range"):
        h.fast = 500  # above high=200
    with pytest.raises(ValueError, match="out of range"):
        h.fast = 1  # below low=5
    with pytest.raises(TypeError):
        h.fast = "twenty"  # type: ignore[assignment]


def test_two_instances_have_independent_values() -> None:
    a = _Host()
    b = _Host()
    a.fast = 25
    b.fast = 99
    assert a.fast == 25
    assert b.fast == 99


# ─── IntParam ───────────────────────────────────────────────────────────────


def test_int_param_default_must_be_in_range() -> None:
    with pytest.raises(ValueError, match=r"default .* out of range"):
        IntParam(default=10, low=20, high=50)


def test_int_param_low_must_be_less_than_high() -> None:
    with pytest.raises(ValueError, match=r"low .* >= high"):
        IntParam(default=10, low=20, high=10)


def test_int_param_rejects_bool_for_int_fields() -> None:
    """Python treats bool as int subclass — we shouldn't accept it for IntParam."""
    p = IntParam(default=20, low=5, high=200)

    class H:
        x = p

    h = H()
    with pytest.raises(TypeError):
        h.x = True  # type: ignore[assignment]


def test_int_param_step_validation() -> None:
    p = IntParam(default=10, low=0, high=100, step=5)

    class H:
        x = p

    h = H()
    h.x = 25  # 25 is a multiple of 5 starting from low=0
    with pytest.raises(ValueError, match="step"):
        h.x = 23  # not a multiple of 5


# ─── FloatParam ─────────────────────────────────────────────────────────────


def test_float_param_default_must_be_in_range() -> None:
    with pytest.raises(ValueError, match=r"default .* out of range"):
        FloatParam(default=2.0, low=0.0, high=1.0)


def test_float_param_accepts_int_for_float_field() -> None:
    """Strategy code typing 3 for a FloatParam shouldn't fail — coerce silently."""
    p = FloatParam(default=0.5, low=0.0, high=10.0)

    class H:
        x = p

    h = H()
    h.x = 3
    assert h.x == 3.0
    assert isinstance(h.x, float)


def test_float_param_rejects_nan() -> None:
    p = FloatParam(default=0.5, low=0.0, high=10.0)

    class H:
        x = p

    h = H()
    with pytest.raises(ValueError, match=r"nan|NaN"):
        h.x = float("nan")


def test_float_param_log_attribute_stored() -> None:
    p = FloatParam(default=1.0, low=0.01, high=100.0, log=True)
    assert p.log is True


# ─── CategoricalParam ───────────────────────────────────────────────────────


def test_categorical_default_must_be_in_choices() -> None:
    with pytest.raises(ValueError, match=r"default .* not in choices"):
        CategoricalParam(default="rsi", choices=("sma", "ema"))


def test_categorical_set_to_unknown_raises() -> None:
    h = _Host()
    with pytest.raises(ValueError, match="not in choices"):
        h.mode = "macd"  # type: ignore[assignment]


def test_categorical_choices_must_be_non_empty() -> None:
    with pytest.raises(ValueError, match="empty"):
        CategoricalParam(default="x", choices=())


# ─── Strategy-like .parameters() introspection ──────────────────────────────


def test_collect_params_via_class_dict_walk() -> None:
    """Equivalent to what `Strategy.parameters()` will do — walk class hierarchy
    and collect Param descriptors."""
    params = {name: attr for name, attr in vars(_Host).items() if isinstance(attr, Param)}
    assert set(params) == {"fast", "slow", "threshold", "mode"}


def test_subclass_inherits_parent_params() -> None:
    class Sub(_Host):
        extra = FloatParam(default=0.1, low=0.0, high=1.0)

    found = {
        name
        for klass in Sub.__mro__
        for name, attr in vars(klass).items()
        if isinstance(attr, Param)
    }
    assert {"fast", "slow", "threshold", "mode", "extra"} <= found


# ─── Hypothesis properties ──────────────────────────────────────────────────


@given(
    default=st.integers(min_value=-1000, max_value=1000),
    low=st.integers(min_value=-2000, max_value=2000),
    high=st.integers(min_value=-2000, max_value=2000),
)
def test_property_int_param_construction_validates_default_in_range(
    default: int, low: int, high: int
) -> None:
    if low >= high or not (low <= default <= high):
        with pytest.raises(ValueError):
            IntParam(default=default, low=low, high=high)
    else:
        p = IntParam(default=default, low=low, high=high)
        assert p.default == default
        assert p.low == low
        assert p.high == high


@given(
    default=st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
    low=st.floats(min_value=-2e6, max_value=2e6, allow_nan=False, allow_infinity=False),
    high=st.floats(min_value=-2e6, max_value=2e6, allow_nan=False, allow_infinity=False),
)
def test_property_float_param_construction_validates_default_in_range(
    default: float, low: float, high: float
) -> None:
    if low >= high or not (low <= default <= high):
        with pytest.raises(ValueError):
            FloatParam(default=default, low=low, high=high)
    else:
        p = FloatParam(default=default, low=low, high=high)
        assert p.default == default


@given(
    low=st.integers(min_value=0, max_value=100),
    high=st.integers(min_value=0, max_value=100),
    val=st.integers(min_value=-200, max_value=200),
)
def test_property_int_param_set_value_either_accepts_or_raises(
    low: int, high: int, val: int
) -> None:
    """Property: a set call either succeeds (value in range) or raises
    cleanly (value out of range / wrong type) — never silently changes
    the value to something else."""
    if low >= high:
        return
    p = IntParam(default=low, low=low, high=high)

    class H:
        x = p

    h = H()
    if low <= val <= high:
        h.x = val
        assert h.x == val
    else:
        with pytest.raises(ValueError):
            h.x = val
