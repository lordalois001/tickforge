"""Indicator framework — base class + per-strategy memoising cache.

Every concrete indicator delivers two equivalent paths:

* `update(bar)` — incremental, O(1) per bar. Used live and by the
  in-loop bar stream.
* `batch_compute(bars)` — pure function over a Polars DataFrame in
  `BAR_SCHEMA`. Used to warm a freshly-constructed indicator from the
  history available at first access.

`tests/unit/indicators/test_equivalence.py` enforces that both paths
produce byte-identical outputs (within float tolerance) for every
built-in indicator. The same discipline as `TickAggregator` /
`BarBuilder` in Phase 1.

Output type: `float | None`. `None` means "not enough history yet"
(e.g. SMA(20) on the first 19 bars). Strategies must `None`-check
before using a value unless they declared a non-zero
`Strategy.warmup_bars`.

`IndicatorCache` lives on the `BacktestContext`. Strategy access is
`ctx.indicator(name, **params, timeframe=...)`; the cache memoises by
`(name, params, timeframe, symbol)` so two `on_bar` calls referencing
the same SMA(20)/M5 share the same instance.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, ClassVar, Literal

import polars as pl

from tickforge.data.types import BAR_SCHEMA, Bar, Timeframe

__all__ = [
    "Indicator",
    "IndicatorCache",
    "IndicatorPane",
    "assert_batch_equals_incremental",
    "register_indicator",
]


IndicatorPane = Literal["main", "sub"]
"""Where the indicator is drawn in the chart UI.

* ``"main"`` — overlaid on the candlestick price scale (moving averages,
  Bollinger Bands, VWAP — anything denominated in price).
* ``"sub"`` — separate sub-pane below the chart (oscillators, ranges —
  anything with a scale that would compress the price axis).

Phase-5 introduces this so the Strategy-Tester replay can route each
indicator to the right surface without hand-coded type checks.
"""


# ─── Indicator base class ────────────────────────────────────────────────────


class Indicator(ABC):
    """Stateful one-symbol-one-timeframe indicator.

    Subclasses set the class-level `INDICATOR_NAME` so the cache can look
    them up by name. Construction parameters live on the subclass and are
    fed by the cache.
    """

    INDICATOR_NAME: ClassVar[str] = ""
    PANE: ClassVar[IndicatorPane] = "sub"

    timeframe: Timeframe
    _history: list[float | None]  # per-bar emitted values; index = bar #

    def __init__(self, *, timeframe: Timeframe) -> None:
        self.timeframe = timeframe
        self._history = []

    # ─── public API ──────────────────────────────────────────────────────

    @property
    def value(self) -> float | None:
        """The current value (after the most recent `update`). None if not
        enough history yet, or if the indicator was never updated."""
        return self._history[-1] if self._history else None

    def value_at(self, n: int = 0) -> float | None:
        """The n-th most recent value (n=0 is current). None if out of range."""
        if n < 0:
            raise ValueError("value_at: n must be >= 0")
        idx = -1 - n
        if -idx > len(self._history):
            return None
        return self._history[idx]

    @abstractmethod
    def update(self, bar: Bar) -> None:
        """Incremental: consume one closed bar, push exactly one value
        (possibly `None`) to `_history`. Must equal the same-position
        value from `batch_compute` for the same input series."""

    @abstractmethod
    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        """Pure function: compute the full output series for `bars` (in
        `BAR_SCHEMA`). Returns `pl.Series` of `Float64` with length
        `bars.height`; positions without enough history are `null`."""


# ─── Indicator registry / cache ─────────────────────────────────────────────


_REGISTRY: dict[str, type[Indicator]] = {}


def register_indicator(name: str) -> Callable[[type[Indicator]], type[Indicator]]:
    """Class decorator: bind the indicator class to `name` in the global
    registry. Idempotent re-registration is allowed (re-imports during
    plugin reload should not crash)."""

    def _wrap(cls: type[Indicator]) -> type[Indicator]:
        cls.INDICATOR_NAME = name
        _REGISTRY[name] = cls
        return cls

    return _wrap


class IndicatorCache:
    """Memoises Indicator instances per `(name, params, timeframe, symbol)`.

    Two strategy callbacks asking for `ctx.indicator("sma", period=20,
    timeframe=Timeframe.M5)` get the **same** instance — so the engine
    only updates each indicator once per bar regardless of how many
    times it's referenced.

    The cache is owned by `BacktestContext`; the engine calls
    `update_for_bar(bar)` after every closed bar so all indicators on
    that timeframe see the bar.
    """

    def __init__(self, symbol: str) -> None:
        self._symbol = symbol
        self._cache: dict[tuple[str, frozenset[tuple[str, Any]], Timeframe], Indicator] = {}

    @property
    def symbol(self) -> str:
        return self._symbol

    def get(
        self,
        name: str,
        *,
        timeframe: Timeframe,
        **params: Any,
    ) -> Indicator:
        """Return the cached instance for `(name, params, timeframe)`, or
        create one. The new instance is **not** pre-warmed here — the
        engine's first `update_for_bar` call after construction starts
        feeding it bars from that point onward. Strategies wanting full
        warm-up declare `warmup_bars` on the Strategy class.
        """
        key = (name, frozenset(params.items()), timeframe)
        if key in self._cache:
            return self._cache[key]
        if name not in _REGISTRY:
            raise KeyError(f"unknown indicator {name!r}; known: {sorted(_REGISTRY)}")
        cls = _REGISTRY[name]
        inst = cls(timeframe=timeframe, **params)
        self._cache[key] = inst
        return inst

    def update_for_bar(self, bar: Bar) -> None:
        """Feed `bar` to every cached indicator whose timeframe matches.

        Called by the engine after a higher-TF bar closes (and once per
        S1 bar for indicators registered on S1, if any).
        """
        for inst in self._cache.values():
            if inst.timeframe is bar.timeframe:
                inst.update(bar)

    def prewarm(self, bars: list[Bar]) -> None:
        """Replay the given closed-bar history through every cached
        indicator. Used by the engine when an indicator is first
        requested after the warmup period (or for state recovery).
        """
        for bar in bars:
            self.update_for_bar(bar)

    def __contains__(self, key: tuple[str, frozenset[tuple[str, Any]], Timeframe]) -> bool:
        return key in self._cache

    def __len__(self) -> int:
        return len(self._cache)

    def handles(self) -> list[tuple[str, dict[str, Any], Timeframe]]:
        """Inventory the cached instances as `(name, params, timeframe)`.

        Used by Phase-5 replay to know which indicators to recompute
        per bar for the overlay; we never expose the live instances
        directly because their `_history` is incrementally fed and the
        replay would otherwise leak across runs.
        """
        return [(name, dict(params), tf) for (name, params, tf) in self._cache]

    def instances(self) -> list[Indicator]:
        """Iterator over cached indicator instances. Phase-5 needs read
        access to ``_history`` after the run, which is fine because the
        cache itself becomes read-only once the engine returns."""
        return list(self._cache.values())


# ─── Equivalence test helper ────────────────────────────────────────────────


def assert_batch_equals_incremental(
    factory: Callable[[], Indicator],
    bars: list[Bar],
    *,
    rel_tol: float = 1e-9,
    abs_tol: float = 1e-12,
) -> None:
    """Assert that `factory()` produces byte-identical output (within
    float tolerance) whether the bars are fed via `update` one-by-one
    or via a single `batch_compute` over the equivalent DataFrame.

    Used in every built-in indicator's test file. Mandatory.
    """
    # Build DataFrame from bars in BAR_SCHEMA shape.
    rows = [
        {
            "time": b.time,
            "symbol": b.symbol,
            "timeframe": b.timeframe.value,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "tick_count": b.tick_count,
            "buy_volume": b.buy_volume,
            "sell_volume": b.sell_volume,
            "vwap": b.vwap,
        }
        for b in bars
    ]
    df = pl.DataFrame(rows, schema=BAR_SCHEMA)

    batch_indicator = factory()
    batch_series = batch_indicator.batch_compute(df).to_list()

    incr_indicator = factory()
    incr_values: list[float | None] = []
    for b in bars:
        incr_indicator.update(b)
        incr_values.append(incr_indicator.value)

    if len(batch_series) != len(incr_values):
        raise AssertionError(
            f"length mismatch: batch={len(batch_series)} vs incremental={len(incr_values)}"
        )

    for i, (ba, bb) in enumerate(zip(batch_series, incr_values, strict=True)):
        if ba is None and bb is None:
            continue
        if ba is None or bb is None:
            raise AssertionError(f"i={i}: batch={ba!r} vs incremental={bb!r} — None disagreement")
        if not math.isclose(ba, bb, rel_tol=rel_tol, abs_tol=abs_tol):
            raise AssertionError(f"i={i}: batch={ba} vs incremental={bb} — out of tolerance")
