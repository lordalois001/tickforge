"""Strategy parameter descriptors.

Strategies declare optimisable knobs as class attributes:

    class MyStrategy(Strategy):
        fast = IntParam(default=20, low=5, high=200)
        slow = IntParam(default=50, low=10, high=400)
        threshold = FloatParam(default=0.5, low=0.0, high=1.0, log=False)
        mode = CategoricalParam(default="ema", choices=("sma", "ema"))

* `MyStrategy.fast` → the `IntParam` descriptor (used by the optimiser
  and the GUI parameter editor for introspection).
* `strategy_instance.fast` → the current `int` value (the default until
  the optimiser sets a different one via assignment).

The descriptor design is on purpose lighter than pydantic: parameters
on a strategy are accessed thousands of times per backtest, so the
hot-path is plain `instance.__dict__` lookup, not validator overhead.

Range / type validation happens at construction (default value) and on
every assignment — fast enough since assignments are rare (once per
optimiser trial), reads are common.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, ClassVar

__all__ = [
    "CategoricalParam",
    "FloatParam",
    "IntParam",
    "Param",
]


class Param[T]:
    """Base class for parameter descriptors.

    Subclasses implement `validate(value) -> coerced_value`. The descriptor
    stores per-instance values in the host instance's `__dict__` under a
    private key so two strategy instances with the same class are
    independent.
    """

    #: Public name set by `__set_name__`. Kept exposed for introspection
    #: tools (GUI parameter editor, optimiser reports).
    name: str

    #: Default value, also exposed for introspection. Subclasses validate
    #: this at construction time so a bad default fails fast.
    default: T

    _STORAGE_PREFIX: ClassVar[str] = "_param_"

    def __init__(self, default: T) -> None:
        self.default = default
        self.name = ""  # set by __set_name__

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name

    def _storage_key(self) -> str:
        return f"{self._STORAGE_PREFIX}{self.name}"

    def __get__(self, instance: object, owner: type | None = None) -> Any:
        if instance is None:
            return self
        return instance.__dict__.get(self._storage_key(), self.default)

    def __set__(self, instance: object, value: T) -> None:
        validated = self.validate(value)
        instance.__dict__[self._storage_key()] = validated

    def validate(self, value: T) -> T:
        """Coerce + range/type-check. Subclasses override; default identity."""
        return value


# ─── IntParam ───────────────────────────────────────────────────────────────


class IntParam(Param[int]):
    """Integer parameter with low/high bounds and optional step."""

    low: int
    high: int
    step: int

    def __init__(self, *, default: int, low: int, high: int, step: int = 1) -> None:
        if low >= high:
            raise ValueError(f"IntParam: low ({low}) >= high ({high})")
        if step <= 0:
            raise ValueError(f"IntParam: step must be > 0, got {step}")
        super().__init__(default)
        self.low = low
        self.high = high
        self.step = step
        # Validate default last so the error message can reference low/high.
        self._check_in_range(default, context="default")
        self._check_step(default, context="default")

    def _check_in_range(self, value: int, *, context: str) -> None:
        if not (self.low <= value <= self.high):
            raise ValueError(
                f"IntParam[{self.name or '?'}]: {context} {value} out of range "
                f"[{self.low}, {self.high}]"
            )

    def _check_step(self, value: int, *, context: str) -> None:
        if self.step == 1:
            return
        if (value - self.low) % self.step != 0:
            raise ValueError(
                f"IntParam[{self.name or '?'}]: {context} {value} does not match "
                f"step {self.step} from low {self.low}"
            )

    def validate(self, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"IntParam[{self.name}]: expected int, got {type(value).__name__}")
        self._check_in_range(value, context="value")
        self._check_step(value, context="value")
        return value


# ─── FloatParam ─────────────────────────────────────────────────────────────


class FloatParam(Param[float]):
    """Float parameter with low/high bounds. `log=True` is a hint for the
    optimiser to sample on a log-uniform scale.

    Ints are silently coerced to floats so user code that types `5` for a
    float parameter doesn't break.
    """

    low: float
    high: float
    step: float | None
    log: bool

    def __init__(
        self,
        *,
        default: float,
        low: float,
        high: float,
        step: float | None = None,
        log: bool = False,
    ) -> None:
        if low >= high:
            raise ValueError(f"FloatParam: low ({low}) >= high ({high})")
        if step is not None and step <= 0:
            raise ValueError(f"FloatParam: step must be > 0 or None, got {step}")
        super().__init__(float(default))
        self.low = float(low)
        self.high = float(high)
        self.step = step
        self.log = log
        self._check_in_range(self.default, context="default")

    def _check_in_range(self, value: float, *, context: str) -> None:
        if math.isnan(value):
            raise ValueError(f"FloatParam[{self.name or '?'}]: {context} is NaN")
        if not (self.low <= value <= self.high):
            raise ValueError(
                f"FloatParam[{self.name or '?'}]: {context} {value} out of range "
                f"[{self.low}, {self.high}]"
            )

    def validate(self, value: float) -> float:
        if isinstance(value, bool):
            raise TypeError(f"FloatParam[{self.name}]: expected float, got bool")
        if not isinstance(value, (int, float)):
            raise TypeError(f"FloatParam[{self.name}]: expected float, got {type(value).__name__}")
        coerced = float(value)
        self._check_in_range(coerced, context="value")
        return coerced


# ─── CategoricalParam ───────────────────────────────────────────────────────


class CategoricalParam(Param[Any]):
    """One of a fixed set of discrete choices. Choices can be of any hashable
    type (strings, enums, ints) — equality is checked with `in`."""

    choices: tuple[Any, ...]

    def __init__(self, *, default: Any, choices: Sequence[Any]) -> None:
        choices_tuple = tuple(choices)
        if not choices_tuple:
            raise ValueError("CategoricalParam: choices must not be empty")
        if default not in choices_tuple:
            raise ValueError(
                f"CategoricalParam: default {default!r} not in choices {choices_tuple!r}"
            )
        super().__init__(default)
        self.choices = choices_tuple

    def validate(self, value: Any) -> Any:
        if value not in self.choices:
            raise ValueError(
                f"CategoricalParam[{self.name}]: {value!r} not in choices {self.choices!r}"
            )
        return value
