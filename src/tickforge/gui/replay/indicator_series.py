"""Pre-compute every indicator the strategy used, aligned to the
primary-timeframe bars so the replay can index into them by ``bar_idx``.

The backtest engine accumulates indicator instances in
``ctx.indicator_cache`` as the strategy requests them on its first
callback. After the run completes the cache contains every
``(name, params, timeframe)`` combination the strategy will ever ask
for, so we can iterate it post-run, call ``Indicator.batch_compute``
against the bar series, and hand the result to the replay UI as a
plain ``dict[handle_id, list[float | None]]``.

**Multi-timeframe behaviour.** Phase 5 ships the *aligned-only* path:
indicators on the strategy's primary timeframe get a per-bar series of
length ``len(bars)``. Indicators on a finer/coarser TF would need
either resampling (lossy) or a separate timeline (more UI surface);
they're skipped here with a warning in the returned struct rather than
silently dropped, so the validation script can detect the gap.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import polars as pl

from tickforge.data.types import BAR_SCHEMA, Bar, Timeframe
from tickforge.indicators.base import _REGISTRY, IndicatorCache, IndicatorPane

__all__ = ["IndicatorSeries", "IndicatorSeriesBundle", "compute_indicator_series"]


@dataclass(frozen=True, slots=True)
class IndicatorSeries:
    """One indicator's per-bar values aligned to the primary timeframe.

    ``handle_id`` is a stable, display-friendly identifier such as
    ``"sma(period=20)@M5"``. Use it as the dict key for the replay UI
    (chart overlay colour, sub-pane line, hover label).
    """

    handle_id: str
    name: str
    params: dict[str, Any]
    timeframe: Timeframe
    pane: IndicatorPane
    values: list[float | None]


@dataclass(frozen=True, slots=True)
class IndicatorSeriesBundle:
    """Result of :func:`compute_indicator_series`.

    ``main`` and ``sub`` separate indicators by their declared
    ``Indicator.PANE`` so the chart side and the oscillator-pane side
    can subscribe to the slice they care about. ``skipped`` lists any
    handles the helper couldn't align (cross-timeframe), with the
    reason — surfaced by the validation script.
    """

    main: list[IndicatorSeries] = field(default_factory=list)
    sub: list[IndicatorSeries] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    def __iter__(self) -> Any:
        yield from self.main
        yield from self.sub

    def by_id(self) -> dict[str, IndicatorSeries]:
        return {s.handle_id: s for s in self}


# ─── helpers ───────────────────────────────────────────────────────────────


def _format_handle_id(name: str, params: dict[str, Any], timeframe: Timeframe) -> str:
    """Stable display id: ``name(p1=v1,p2=v2)@TF``.

    Params are sorted for determinism — two runs with the same
    indicator handle must produce the same id, regardless of which
    order the strategy registered the kwargs.
    """
    if params:
        param_str = ",".join(f"{k}={params[k]}" for k in sorted(params))
        return f"{name}({param_str})@{timeframe.value}"
    return f"{name}@{timeframe.value}"


def _bars_to_dataframe(bars: list[Bar]) -> pl.DataFrame:
    """Convert a Bar list to a polars DataFrame in ``BAR_SCHEMA``."""
    return pl.DataFrame(
        {
            "time": [b.time for b in bars],
            "symbol": [b.symbol for b in bars],
            "timeframe": [b.timeframe.value for b in bars],
            "open": [b.open for b in bars],
            "high": [b.high for b in bars],
            "low": [b.low for b in bars],
            "close": [b.close for b in bars],
            "volume": [b.volume for b in bars],
            "tick_count": [b.tick_count for b in bars],
            "buy_volume": [b.buy_volume for b in bars],
            "sell_volume": [b.sell_volume for b in bars],
            "vwap": [b.vwap for b in bars],
        },
        schema=BAR_SCHEMA,
    )


def _series_to_list(series: Any) -> list[float | None]:
    """Polars Series of Float64 with nulls → ``list[float | None]``."""
    out: list[float | None] = []
    for v in series.to_list():
        if v is None or (isinstance(v, float) and math.isnan(v)):
            out.append(None)
        else:
            out.append(float(v))
    return out


# ─── main entry point ──────────────────────────────────────────────────────


def compute_indicator_series(
    *,
    indicator_cache: IndicatorCache,
    primary_bars: list[Bar],
    primary_timeframe: Timeframe,
) -> IndicatorSeriesBundle:
    """Recompute every cached indicator against ``primary_bars``.

    The backtest engine fed indicators incrementally during the run.
    For the replay overlay we need values aligned to the primary-
    timeframe bar sequence the user is scrubbing through; running
    ``batch_compute`` once after the fact is both faster than reading
    ``Indicator._history`` (which is timeframe-internal, not aligned)
    and re-verifies the batch/incremental equivalence the indicator
    framework already asserts in tests.

    Indicators whose declared timeframe differs from ``primary_timeframe``
    are skipped with a reason; the replay UI ignores them.
    """
    bundle = IndicatorSeriesBundle()
    if not primary_bars or len(indicator_cache) == 0:
        return bundle

    bars_df = _bars_to_dataframe(primary_bars)

    for name, params, tf in indicator_cache.handles():
        if tf is not primary_timeframe:
            bundle.skipped.append(
                (
                    _format_handle_id(name, params, tf),
                    f"timeframe {tf.value} != primary {primary_timeframe.value}",
                )
            )
            continue

        cls = _REGISTRY.get(name)
        if cls is None:
            bundle.skipped.append(
                (_format_handle_id(name, params, tf), f"unknown indicator {name!r}")
            )
            continue

        # Construct a fresh instance for the batch path — never reach
        # into the live instance's `_history`; that's the cache's
        # private state and is timeframe-internal.
        try:
            inst = cls(timeframe=tf, **params)
            values = _series_to_list(inst.batch_compute(bars_df))
        except (ValueError, TypeError, KeyError) as exc:
            bundle.skipped.append(
                (_format_handle_id(name, params, tf), f"batch_compute failed: {exc}")
            )
            continue

        series = IndicatorSeries(
            handle_id=_format_handle_id(name, params, tf),
            name=name,
            params=params,
            timeframe=tf,
            pane=cls.PANE,
            values=values,
        )
        if cls.PANE == "main":
            bundle.main.append(series)
        else:
            bundle.sub.append(series)

    return bundle
