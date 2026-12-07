"""Worker-side code for the parallel optimizer pool.

This module lives in its own file because the worker process must be
able to `import tickforge.optimization.pool_worker` cleanly without
dragging in anything that only the parent needs (asyncpg pools, GUI
imports, etc.). The functions exposed here are picklable and
top-level — `ProcessPoolExecutor` resolves them by their full dotted
name in the worker's `sys.modules`.

## Design

A worker is a long-lived process. The pool starts N workers; each
runs `init_worker(...)` once via `ProcessPoolExecutor(initializer=)`
to load the bars and discover plugin strategies, and then handles
many `run_trial(...)` calls before it exits.

Module-level globals (`_BARS`, `_SYMBOL_INFO`, `_REGISTRY`, `_ENGINE`)
hold the per-worker state. This is the standard
`ProcessPoolExecutor.initializer` pattern — it avoids pickling the
bar DataFrame on every submit (a 70 MB DataFrame across 100 trials x
8 workers would be GBs of pickle traffic).

## Strategy lookup

The parent passes a `strategy_name` and a `plugin_dir`; the worker
does NOT receive the class itself. It re-scans the plugin directory
on init via `Registry.scan()` and stores the resulting class map.
This keeps plugin and built-in strategies symmetric — the same
discovery machinery the GUI uses works for parallel evaluation.

The discovery filter skips `_*.py` files, so test fixtures meant for
the pool must use plain (non-underscored) filenames.

## What gets returned

Workers return a `_WorkerResult` — a small dataclass with the metrics
dict, `final_cash`, `trade_count`, and the duration. No `EventLog`,
no equity DataFrame, no `IndicatorCache`. The parent persists the
result and discards the worker's reply object on the next iteration.
If the run raises, the worker returns `error_message` populated and
the rest of the fields set to safe defaults.
"""

from __future__ import annotations

import math
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import polars as pl

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.types import AssetClass, SymbolInfo
from tickforge.discovery.registry import Registry

if TYPE_CHECKING:
    from tickforge.data.types import Bar
    from tickforge.strategy.base import Strategy

__all__ = [
    "init_worker",
    "run_trial",
]


# ─── module-level worker state ──────────────────────────────────────────────

_BARS: list[Bar] | None = None
_SYMBOL_INFO: SymbolInfo | None = None
_REGISTRY: dict[str, type[Strategy]] = {}
_ENGINE: BacktestEngine | None = None


@dataclass(slots=True)
class _WorkerResult:
    """Worker → parent return value. Picklable, no engine references.

    `error_message` is `None` on success. When set, the metrics dict
    is empty and `final_cash` / `trade_count` are zero — the parent
    treats the whole trial as failed and routes the error to the
    `optimizer_trials.error_message` column.
    """

    metrics: dict[str, float | None]
    final_cash: float
    trade_count: int
    duration_ms: int
    error_message: str | None = None
    error_traceback: str | None = field(default=None, repr=False)


# ─── initializer ────────────────────────────────────────────────────────────


def init_worker(
    bars_parquet_path: str,
    symbol_info: dict[str, Any],
    plugin_dir: str | None,
) -> None:
    """Pool initializer. Runs once per worker process.

    Loads the bars from a parquet file the parent wrote to disk before
    starting the pool, materialises the strategy registry, and creates
    a no-repo `BacktestEngine` (workers never touch the DB — that's
    the parent's job, per plan adjustment).

    A failure here propagates to the parent as an
    `BrokenProcessPool` because the worker dies during init — that's
    the correct loud-failure mode. Recovering silently from a broken
    init would mask data-path bugs.
    """
    # Module-level globals are intentional here: this is the
    # `ProcessPoolExecutor.initializer` pattern. Each worker process
    # has its own module instance, so the "global" is per-process
    # state, not shared mutable state across workers.
    global _BARS, _SYMBOL_INFO, _REGISTRY, _ENGINE  # noqa: PLW0603

    df = pl.read_parquet(bars_parquet_path)
    _BARS = list(TickAggregator.iter_bars(df))

    _SYMBOL_INFO = SymbolInfo(
        symbol=symbol_info["symbol"],
        asset_class=AssetClass(symbol_info["asset_class"]),
        tick_size=float(symbol_info["tick_size"]),
        tick_value=float(symbol_info["tick_value"]),
        currency=symbol_info.get("currency", "USD"),
        description=symbol_info.get("description"),
    )

    _REGISTRY = {}
    if plugin_dir is not None:
        registry = Registry()
        result = registry.scan(strategies_dir=Path(plugin_dir))
        # Registry returns a dict[name, cls] in `result.strategies`;
        # the worker key is the python class name so the parent can
        # pass `strategy_cls.__name__` directly.
        for cls in result.strategies.values():
            _REGISTRY[cls.__name__] = cls

    _ENGINE = BacktestEngine(repo=None)


# ─── per-trial entry point ──────────────────────────────────────────────────


def run_trial(
    strategy_name: str,
    params: dict[str, Any],
    initial_cash: float,
    close_open_positions_at_end: bool,
    slippage: Any,
    commission: Any,
) -> _WorkerResult:
    """Execute one trial in the worker. Returns a `_WorkerResult`.

    `slippage` / `commission` are passed through as picklable model
    instances — Python's dataclasses pickle cleanly without further
    work. `None` keeps the engine's defaults.

    Any exception is caught and routed back to the parent as an
    `error_message` + `error_traceback` so a broken parameter
    combination on one trial doesn't poison the rest of the pool.
    """
    t0 = time.perf_counter()
    if _BARS is None or _SYMBOL_INFO is None or _ENGINE is None:
        return _WorkerResult(
            metrics={},
            final_cash=0.0,
            trade_count=0,
            duration_ms=0,
            error_message="worker not initialised; init_worker() did not run",
        )
    strategy_cls = _REGISTRY.get(strategy_name)
    if strategy_cls is None:
        available = ", ".join(sorted(_REGISTRY))
        return _WorkerResult(
            metrics={},
            final_cash=0.0,
            trade_count=0,
            duration_ms=0,
            error_message=(
                f"strategy {strategy_name!r} not in worker registry. Known: {available}"
            ),
        )

    try:
        strategy = strategy_cls.from_params(params)
        result = _ENGINE.run_with_bars(
            strategy=strategy,
            bars=_BARS,
            symbol_info=_SYMBOL_INFO,
            initial_cash=initial_cash,
            slippage=slippage,
            commission=commission,
            close_open_positions_at_end=close_open_positions_at_end,
        )
    except Exception as exc:
        return _WorkerResult(
            metrics={},
            final_cash=0.0,
            trade_count=0,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            error_message=f"{type(exc).__name__}: {exc}",
            error_traceback=traceback.format_exc(),
        )

    return _WorkerResult(
        metrics={k: _to_finite(v) for k, v in result.metrics.items()},
        final_cash=float(result.final_cash),
        trade_count=len(result.trades),
        duration_ms=int((time.perf_counter() - t0) * 1000),
    )


def _to_finite(v: float | None) -> float | None:
    """Pass numeric metrics through unchanged. The repository's JSONB
    column persists float / None; NaN / inf would break the JSON encoder
    so they're coerced to None at the worker boundary."""
    if v is None:
        return None
    f = float(v)
    if math.isnan(f) or math.isinf(f):
        return None
    return f
