"""Tests for the Phase-3 `Strategy` ABC.

The context (`StrategyContext` / `BacktestContext`) gets its own test file;
this one focuses on the ABC contract and the `__init_subclass__`
metadata validation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tradeview.data.types import Bar, Timeframe
from tradeview.exceptions import StrategyContractError
from tradeview.optimization.params import FloatParam, IntParam
from tradeview.strategy import base as strategy_base_module
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

# ─── happy path ─────────────────────────────────────────────────────────────


class _OK(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def test_strategy_subclass_with_version_works() -> None:
    s = _OK()
    assert s.version == "0.1.0"


def test_strategy_name_defaults_to_class_name() -> None:
    assert _OK.name == "_OK"


def test_strategy_default_timeframes_is_m1() -> None:
    assert list(_OK.timeframes) == [Timeframe.M1]


# ─── __init_subclass__ validation ──────────────────────────────────────────


def test_subclass_without_version_raises() -> None:
    with pytest.raises(TypeError, match="version"):

        class _Bad(Strategy):
            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass


def test_subclass_with_non_semver_version_raises() -> None:
    with pytest.raises(ValueError, match=r"SemVer"):

        class _Bad(Strategy):
            version = "v1"  # not SemVer

            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass


def test_subclass_with_empty_timeframes_raises() -> None:
    with pytest.raises(ValueError, match=r"timeframes"):

        class _Bad(Strategy):
            version = "0.1.0"
            timeframes = ()

            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass


def test_subclass_with_negative_warmup_raises() -> None:
    with pytest.raises(ValueError, match=r"warmup_bars"):

        class _Bad(Strategy):
            version = "0.1.0"
            warmup_bars = -1

            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass


def test_abstract_subclass_skips_validation() -> None:
    """Intermediate abstract subclasses don't need version etc. — they're
    not concrete strategies, they're meant to be subclassed further.
    """

    class _AbstractBase(Strategy):
        # No on_bar implementation -> stays abstract.
        def some_helper(self) -> int:
            return 1

    # No exception — _AbstractBase is still abstract.
    assert _AbstractBase.__abstractmethods__  # type: ignore[attr-defined]


def test_subclass_must_implement_on_bar() -> None:
    """The abstract method is still required even with all metadata set."""

    class _MissingOnBar(Strategy):
        version = "0.1.0"

    with pytest.raises(TypeError):
        _MissingOnBar()  # type: ignore[abstract]


# ─── SemVer acceptance / rejection ─────────────────────────────────────────


@pytest.mark.parametrize(
    "version",
    ["0.1.0", "1.0.0", "10.20.30", "1.2.3-rc1", "1.2.3+meta", "1.2.3-rc1+meta"],
)
def test_subclass_with_valid_semver(version: str) -> None:
    cls = type(
        "_DynCls",
        (Strategy,),
        {
            "version": version,
            "on_bar": lambda self, ctx, bar: None,
        },
    )
    assert cls.version == version


@pytest.mark.parametrize("version", ["1.0", "1", "v1.0.0", "1.0.0.0", "", "1.0.beta", "1.a.0"])
def test_subclass_with_invalid_semver_raises(version: str) -> None:
    with pytest.raises((TypeError, ValueError)):
        type(
            "_DynCls",
            (Strategy,),
            {
                "version": version,
                "on_bar": lambda self, ctx, bar: None,
            },
        )


# ─── Parameter introspection ───────────────────────────────────────────────


class _Parametrised(Strategy):
    version = "0.1.0"
    fast = IntParam(default=20, low=5, high=200)
    slow = IntParam(default=50, low=10, high=400)
    threshold = FloatParam(default=0.5, low=0.0, high=1.0)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def test_parameters_classmethod_finds_all_param_descriptors() -> None:
    params = _Parametrised.parameters()
    assert set(params) == {"fast", "slow", "threshold"}
    assert isinstance(params["fast"], IntParam)


def test_parameters_classmethod_finds_inherited_descriptors() -> None:
    class _Sub(_Parametrised):
        version = "0.2.0"
        extra = FloatParam(default=0.1, low=0.0, high=1.0)

    params = _Sub.parameters()
    assert {"fast", "slow", "threshold", "extra"} <= set(params)


def test_parameters_subclass_can_shadow_base() -> None:
    """A subclass redefining `fast` with a tighter range wins."""

    class _Tighter(_Parametrised):
        version = "0.2.0"
        fast = IntParam(default=10, low=5, high=20)

    p = _Tighter.parameters()
    assert isinstance(p["fast"], IntParam)
    assert p["fast"].high == 20


def test_strategy_instance_param_access_returns_default() -> None:
    s = _Parametrised()
    assert s.fast == 20
    assert s.slow == 50
    assert s.threshold == 0.5


# ─── lifecycle method defaults ─────────────────────────────────────────────


def _bar() -> Bar:
    return Bar(
        time=datetime(2024, 1, 1, tzinfo=UTC),
        symbol="ES",
        timeframe=Timeframe.M1,
        open=100.0,
        high=100.0,
        low=100.0,
        close=100.0,
    )


def test_default_on_start_on_tick_on_fill_on_stop_are_noops() -> None:
    s = _OK()
    # All four defaults should be no-ops — no return value, no exception.
    s.on_start(None)  # type: ignore[arg-type]
    s.on_tick(None, None)  # type: ignore[arg-type]
    s.on_fill(None, None, None)  # type: ignore[arg-type]
    s.on_stop(None)  # type: ignore[arg-type]


def test_hidden_flag_propagates() -> None:
    class _Hidden(Strategy):
        version = "0.1.0"
        hidden = True

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    assert _Hidden.hidden is True
    assert _OK.hidden is False


def test_warmup_bars_default_zero() -> None:
    assert _OK.warmup_bars == 0


def test_warmup_bars_can_be_set() -> None:
    class _WithWarmup(Strategy):
        version = "0.1.0"
        warmup_bars = 50

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    assert _WithWarmup.warmup_bars == 50


# ─── multi-timeframe declaration ───────────────────────────────────────────


def test_multi_timeframe_declaration() -> None:
    class _Multi(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M1, Timeframe.M5, Timeframe.M15)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    assert list(_Multi.timeframes) == [Timeframe.M1, Timeframe.M5, Timeframe.M15]


# ─── Phase 5c: uses_bar_updates + on_bar_update ────────────────────────────


def test_uses_bar_updates_defaults_to_false() -> None:
    """Default keeps every pre-5c strategy on the close-based path
    with zero engine overhead."""
    assert _OK.uses_bar_updates is False


def test_uses_bar_updates_can_be_set_on_subclass() -> None:
    class _IntraBar(Strategy):
        version = "0.1.0"
        uses_bar_updates = True

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    assert _IntraBar.uses_bar_updates is True


def test_on_bar_update_default_is_no_op() -> None:
    """Strategies that flip `uses_bar_updates=True` but don't override
    `on_bar_update` get a no-op default — same convention as the other
    optional lifecycle methods."""

    class _NoOverride(Strategy):
        version = "0.1.0"
        uses_bar_updates = True

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    inst = _NoOverride()
    # Calling the default returns None and must not raise.
    inst.on_bar_update(ctx=None, forming_bar=None, is_closed=False)  # type: ignore[arg-type]
    inst.on_bar_update(ctx=None, forming_bar=None, is_closed=True)  # type: ignore[arg-type]


def test_on_bar_update_can_be_overridden() -> None:
    seen: list[tuple[bool, str]] = []

    class _Override(Strategy):
        version = "0.1.0"
        uses_bar_updates = True

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

        def on_bar_update(
            self,
            ctx: StrategyContext,
            forming_bar: Bar,
            is_closed: bool,
        ) -> None:
            seen.append((is_closed, "tagged"))

    inst = _Override()
    inst.on_bar_update(ctx=None, forming_bar=None, is_closed=False)  # type: ignore[arg-type]
    inst.on_bar_update(ctx=None, forming_bar=None, is_closed=True)  # type: ignore[arg-type]
    assert seen == [(False, "tagged"), (True, "tagged")]


def test_on_bar_update_signature_does_not_require_uses_bar_updates() -> None:
    """A strategy may declare on_bar_update without flipping the flag.
    The engine just won't call it, but declaration is still valid —
    useful for libraries that ship strategies meant to be used both
    ways depending on user choice."""

    class _Declared(Strategy):
        version = "0.1.0"

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

        def on_bar_update(
            self,
            ctx: StrategyContext,
            forming_bar: Bar,
            is_closed: bool,
        ) -> None:
            pass

    assert _Declared.uses_bar_updates is False  # default still applies


def test_uses_bar_updates_propagates_through_inheritance() -> None:
    """An intermediate base class that flips uses_bar_updates=True
    propagates the flag to its concrete subclasses without each one
    having to repeat the declaration."""

    class _IntraBase(Strategy):
        version = "0.1.0"
        uses_bar_updates = True

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    class _Concrete(_IntraBase):
        pass

    assert _Concrete.uses_bar_updates is True


def test_on_bar_update_is_not_abstract() -> None:
    """Strategies must NOT be forced to implement on_bar_update just
    to subclass Strategy. The flag is the opt-in; the method has a
    default. A class that doesn't override either still instantiates."""

    class _NoOpt(Strategy):
        version = "0.1.0"

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    inst = _NoOpt()
    assert inst is not None


# Smoke: import path stable
def test_strategy_is_importable_from_canonical_location() -> None:
    assert strategy_base_module.Strategy is Strategy


# `_bar` is unused here but kept for the future context-coupled tests.
_ = _bar


# ─── from_params + constructor contract (Phase 5b) ─────────────────────────


def test_from_params_default_calls_zero_arg_constructor_and_assigns() -> None:
    class _Params(Strategy):
        version = "0.1.0"
        fast = IntParam(default=10, low=1, high=100)
        slow = IntParam(default=50, low=1, high=200)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = _Params.from_params({"fast": 5, "slow": 30})
    assert s.fast == 5
    assert s.slow == 30


def test_from_params_validates_via_param_descriptor() -> None:
    class _Params(Strategy):
        version = "0.1.0"
        fast = IntParam(default=10, low=1, high=100)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    # IntParam range violation must surface — `from_params` goes through
    # the descriptor, not raw __dict__ assignment.
    with pytest.raises(ValueError, match="out of range"):
        _Params.from_params({"fast": 999})


def test_from_params_silently_ignores_unknown_keys() -> None:
    class _Params(Strategy):
        version = "0.1.0"
        fast = IntParam(default=10, low=1, high=100)

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = _Params.from_params({"fast": 7, "removed_param": "ignored"})
    assert s.fast == 7


def test_required_init_args_without_from_params_override_raises_contract_error() -> None:
    """A strategy with required __init__ args must override from_params.

    Catching this at class-definition time produces an actionable error
    instead of a confusing TypeError from inside the optimizer when it
    tries to do `cls()` with no args.
    """
    with pytest.raises(StrategyContractError, match="positional arguments"):

        class _BadCtor(Strategy):
            version = "0.1.0"

            def __init__(self, required_thing: str) -> None:
                self.thing = required_thing

            def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
                pass


def test_required_init_args_with_from_params_override_is_fine() -> None:
    """If the subclass takes responsibility via from_params, accept it."""

    class _OkCtor(Strategy):
        version = "0.1.0"

        def __init__(self, required_thing: str) -> None:
            self.thing = required_thing

        @classmethod
        def from_params(cls, params: dict[str, object]) -> Strategy:
            instance = cls(required_thing=str(params.get("thing", "default")))
            for key, value in params.items():
                if key in cls.parameters():
                    setattr(instance, key, value)
            return instance

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = _OkCtor.from_params({"thing": "custom"})
    assert isinstance(s, _OkCtor)
    assert s.thing == "custom"


def test_default_args_in_init_dont_trigger_contract_error() -> None:
    class _Defaults(Strategy):
        version = "0.1.0"

        def __init__(self, optional_thing: str = "x") -> None:
            self.thing = optional_thing

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = _Defaults()
    assert s.thing == "x"


def test_var_args_in_init_dont_trigger_contract_error() -> None:
    class _Star(Strategy):
        version = "0.1.0"

        def __init__(self, *args: object, **kwargs: object) -> None:
            self.args = args
            self.kwargs = kwargs

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

    s = _Star()
    assert s.args == ()


_ = timedelta
