"""Strategy base class (Phase 3 — full rebuild).

A `Strategy` subclass declares its metadata as class attributes and
implements lifecycle callbacks. The engine instantiates the strategy,
spawns one BarBuilder per declared timeframe, and routes closed bars
through `on_bar`.

Lifecycle:

* `on_start(ctx)` — once before the first 1s bar.
* `on_bar(ctx, bar)` — once per closed bar of any declared timeframe.
* `on_tick(ctx, tick)` — currently **never fired in backtest** (Phase 3
  is bar-driven). Only live runs (Phase 6) or future tick-aware matching
  will invoke this. Default no-op.
* `on_fill(ctx, fill, trade)` — fires when one of this strategy's orders
  fills. `trade` is the Trade record if the fill closed (or reduced) the
  current position; `None` for opening / growing fills. A reversal is
  emitted as two distinct `on_fill` calls (close first with `trade`,
  then re-open with `trade=None`) so the meaning is unambiguous.
* `on_stop(ctx)` — once after the last 1s bar (or after force-flatten
  if `close_open_positions_at_end=True`).

Class-attribute metadata required:

* `version` — SemVer string. **No default**; subclasses must set it
  explicitly so a backtest report can record exactly which strategy
  version produced which numbers.

Class-attribute metadata with defaults:

* `name` — defaults to the class name when left empty.
* `description` — for the GUI strategy picker.
* `author` — for credit / contact in shared deployments.
* `hidden` — `True` keeps the strategy out of discovery / GUI lists.
* `timeframes` — non-empty sequence of `Timeframe`. Default `(M1,)`.
* `warmup_bars` — int. When `> 0`, the engine will silently run the
  first `warmup_bars` bars before firing any strategy callback, so the
  strategy's indicators have history to work with. Default `0`
  (strategy handles `None` from `Indicator.value` itself).

Parameters: declare as class-level `Param` descriptors
(`tickforge.optimization.params`). `Strategy.parameters()` returns the
full {name: Param} map (including inherited from base classes).
"""

from __future__ import annotations

import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar

from tickforge.data.types import Timeframe
from tickforge.exceptions import StrategyContractError
from tickforge.optimization.params import Param

if TYPE_CHECKING:
    from tickforge.backtest.types import Fill, Trade
    from tickforge.data.types import Bar, Tick
    from tickforge.strategy.context import StrategyContext

__all__ = ["Strategy"]


# Permissive SemVer regex covering `MAJOR.MINOR.PATCH` plus optional
# pre-release / build metadata (e.g. `0.1.0-rc1`, `1.2.3+meta`).
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


class Strategy(ABC):
    """Subclass and implement `on_bar`. Set `version` and override
    `timeframes` if you need anything other than `(Timeframe.M1,)`.
    """

    # ─── class-level metadata (declarative) ─────────────────────────────

    name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    author: ClassVar[str] = ""
    version: ClassVar[str]  # no default — subclasses must set
    hidden: ClassVar[bool] = False
    timeframes: ClassVar[Sequence[Timeframe]] = (Timeframe.M1,)
    warmup_bars: ClassVar[int] = 0
    uses_bar_updates: ClassVar[bool] = False
    """Phase 5c opt-in: when True, the engine fires `on_bar_update` for
    this strategy on every 1s bar (with `is_closed=False`) plus one
    final call at the higher-TF boundary (with `is_closed=True`) right
    before `on_bar` for the closed bar.

    Default `False` is the close-based path — `on_bar_update` is never
    called, no engine overhead, every pre-5c strategy keeps its exact
    behaviour. Set to `True` for breakout-confirmation, trailing-SL
    adjustments, or other intra-bar reactivity. See CLAUDE.md's
    Strategy-Lifecycle invariant and docs/strategy-guide.md for the
    decision matrix and the look-ahead protection rules.
    """

    # ─── subclass validation ────────────────────────────────────────────

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        # Skip validation for still-abstract subclasses (intermediate bases
        # that haven't implemented `on_bar` yet). NOTE: ABCMeta sets
        # `__abstractmethods__` *after* `__init_subclass__` runs, so we can't
        # rely on it here — we walk the class for methods still flagged
        # `__isabstractmethod__`.
        for attr_name in dir(cls):
            attr = getattr(cls, attr_name, None)
            if getattr(attr, "__isabstractmethod__", False):
                return

        if not getattr(cls, "version", None):
            raise TypeError(
                f"{cls.__name__}: class attribute `version` is required "
                f"(use a SemVer string like '0.1.0')"
            )
        if not _SEMVER_RE.match(cls.version):
            raise ValueError(
                f"{cls.__name__}: `version` {cls.version!r} is not a valid SemVer string"
            )
        if not cls.timeframes:
            raise ValueError(f"{cls.__name__}: `timeframes` must not be empty")
        if cls.warmup_bars < 0:
            raise ValueError(f"{cls.__name__}: `warmup_bars` must be >= 0, got {cls.warmup_bars}")
        # Auto-fill name from class name when not explicitly set. We
        # write it on the class so downstream introspection picks it up.
        if not cls.name:
            cls.name = cls.__name__

        # Constructor contract (Phase 5b): the optimizer instantiates every
        # trial via `cls.from_params({...})`. The default `from_params`
        # implementation calls `cls()` with no args and then assigns each
        # param via its descriptor. So if `__init__` takes required positional
        # args AND `from_params` has not been overridden, the strategy is
        # structurally incompatible with the optimizer.
        if not cls._has_overridden_from_params() and cls._init_requires_args():
            raise StrategyContractError(
                f"{cls.__name__}: `__init__` requires positional arguments. "
                f"Strategies must either be no-arg constructible (so the "
                f"optimizer can call `{cls.__name__}()`) or override "
                f"`from_params(cls, params: dict[str, Any]) -> Strategy` "
                f"to handle the construction explicitly."
            )

    # ─── construction (Phase-5b optimizer contract) ─────────────────────

    @classmethod
    def from_params(cls, params: dict[str, Any]) -> Strategy:
        """Instantiate the strategy with the given parameter values.

        The default implementation calls `cls()` with no arguments and then
        assigns each entry of `params` through the matching `Param`
        descriptor (so values are validated against the declared range).
        Subclasses with a required-args `__init__` must override this — the
        engine catches that mismatch in `__init_subclass__` at class-
        definition time and raises `StrategyContractError`, so the
        optimizer never sees the broken construction at runtime.

        Unknown parameter names are silently ignored: an optimizer-side
        search-space may include keys for parameters that have since been
        removed, and we'd rather degrade gracefully than crash the trial.
        """
        instance = cls()
        descriptors = cls.parameters()
        for key, value in params.items():
            if key in descriptors:
                setattr(instance, key, value)
        return instance

    # ─── internal: contract checks ──────────────────────────────────────

    @classmethod
    def _has_overridden_from_params(cls) -> bool:
        """True if a non-base subclass redefines `from_params`."""
        return cls.from_params.__func__ is not Strategy.from_params.__func__  # type: ignore[attr-defined]

    @classmethod
    def _init_requires_args(cls) -> bool:
        """True if `cls.__init__` cannot be called with no positional args.

        Treats `*args` / `**kwargs` as no-arg-compatible (because they
        accept the empty call). Only required positional / positional-or-
        keyword parameters without defaults make the constructor
        incompatible with the optimizer's `cls()` call.
        """
        init = cls.__init__
        # `object.__init__` is the implicit one — definitely no-arg-compatible.
        if init is object.__init__:
            return False
        try:
            sig = inspect.signature(init)
        except (TypeError, ValueError):  # pragma: no cover — defensive
            return False
        for name, param in sig.parameters.items():
            if name == "self":
                continue
            if param.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                continue
            if param.default is inspect.Parameter.empty:
                return True
        return False

    # ─── introspection ──────────────────────────────────────────────────

    @classmethod
    def parameters(cls) -> dict[str, Param[object]]:
        """Return {name: Param} for every Param descriptor on this class
        and its base classes.

        Walked in MRO order (subclass overrides base, last wins) so a
        subclass can shadow an inherited Param with a tighter range.
        """
        params: dict[str, Param[object]] = {}
        for klass in reversed(cls.__mro__):
            for attr_name, attr in vars(klass).items():
                if isinstance(attr, Param):
                    params[attr_name] = attr
        return params

    # ─── lifecycle ──────────────────────────────────────────────────────

    @abstractmethod
    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        """Called once per closed bar of a declared timeframe.

        Orders placed via `ctx.buy / sell / submit_bracket` go to the
        pending queue and become eligible for matching against the **next**
        1s bar — never the current one. This is the latency invariant
        defined in `docs/backtest-semantics.md`.
        """

    def on_start(self, ctx: StrategyContext) -> None:  # noqa: B027
        """Called once before the first 1s bar. Default: no-op."""

    def on_bar_update(  # noqa: B027
        self,
        ctx: StrategyContext,
        forming_bar: Bar,
        is_closed: bool,
    ) -> None:
        """Called per 1s bar while a higher-TF bar is still forming
        (Phase 5c, opt-in via `uses_bar_updates=True`).

        ``forming_bar.open`` is fixed at the bucket's start; ``high``,
        ``low``, and ``close`` evolve as 1s bars are absorbed. ``close``
        is always the last *completed* 1s bar's close — never future
        data. The look-ahead invariant is engine-enforced and
        property-tested.

        ``is_closed=False`` while the higher-TF bar is still forming;
        the engine fires one final ``is_closed=True`` call right at the
        TF boundary, immediately before the matching ``on_bar(closed)``
        call. Use ``is_closed`` to distinguish "still developing — make
        a tentative decision" from "this is the close-state, last chance
        to act before the next bar starts".

        Orders placed here follow the same broker-latency invariant as
        ``on_bar``: they go to the pending queue and become eligible
        for matching only on the *next* 1s bar. The engine never lets
        an intra-bar order match against the 1s bar that triggered the
        callback.

        Default: no-op. Strategies that don't set ``uses_bar_updates``
        never see this method invoked, so leaving it un-overridden has
        zero runtime cost in the close-based path.
        """

    def on_tick(self, ctx: StrategyContext, tick: Tick) -> None:  # noqa: B027
        """Called per raw tick. **Phase 3 backtest never invokes this**;
        only the Live mode (Phase 6) or future tick-aware backtest matching
        will. Default: no-op.

        Strategies that need second-level reactivity in backtest should
        declare `Timeframe.S1` in `timeframes` and use `on_bar` — that is
        the supported path today.
        """

    def on_fill(  # noqa: B027
        self,
        ctx: StrategyContext,
        fill: Fill,
        trade: Trade | None,
    ) -> None:
        """Called for every fill of one of this strategy's orders.

        `trade` is the closed Trade when the fill reduces or fully closes
        the current position; `None` when the fill opens a new position
        or grows an existing one. A reversal (e.g. long-2 → sell-3) fires
        on_fill **twice**: first the closing leg with `trade` set, then
        the opening leg with `trade=None`. This makes the semantics of
        `trade is None` unambiguous.
        """

    def on_stop(self, ctx: StrategyContext) -> None:  # noqa: B027
        """Called once after the last 1s bar (and after any
        force-flatten when `close_open_positions_at_end=True`). Default:
        no-op."""
