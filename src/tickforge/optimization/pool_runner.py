"""Parallel `PoolOptimizerRunner` — ProcessPoolExecutor + cache + persist.

The sequential `OptimizerRunner` is the reference implementation; the
pool runner is built on the same persistence + cache + version-guard
machinery but fans the trial loop out to N worker processes.

## Architecture decisions (Phase 5b plan adjustments #4-6)

1. **Worker boundary**: workers receive a `strategy_name` + a
   `plugin_dir`, not the strategy class itself. The worker's
   initializer scans the plugin directory via
   `Registry.scan(plugin_dir)` once and caches the result. Plugin
   strategies and built-in strategies look identical from the
   parent's perspective.

2. **Bars-sharing**: the parent writes the resolved bars to a temp
   parquet file ONCE before the pool starts, then passes the path
   into `ProcessPoolExecutor(initializer=init_worker, initargs=...)`.
   Workers read the parquet on init and keep the resulting bar list
   in module-level state. Zero pickle traffic for bars per trial.
   The temp file is cleaned up after the run.

3. **DB persistence in the parent only**. Workers return compact
   `_WorkerResult` records (metrics + final_cash + trade_count); the
   parent INSERTs into `optimizer_trials` / `backtest_runs`. Reasons:
   no DB-pool multiplication, workers are stateless and trivially
   testable, a crashing worker can't leave half-written rows.

## Cache hits stay synchronous

A cache-hit trial does no work — looking it up takes one async DB
round-trip. We do those in the parent on the main loop instead of
funnelling them through the pool. This avoids worker-startup cost
on a sweep that's largely re-running an existing parameter set.

## Submission strategy

We keep a sliding window of `n_workers * 2` pending futures so the
pool stays saturated without unbounded memory pressure from a
several-hundred-trial sweep all-in-flight. The optimizer's
`record()` is called as each future resolves, so adaptive samplers
(Bayesian) get feedback before the next batch of trials is
submitted.

The order in which futures resolve is non-deterministic. The
`trial_number` we attach is the order in which the optimizer
**emitted** the trial, not the order in which it completed. The
optimizer's `record(trial_number, value)` accepts the trial_number
the optimizer itself returned, so an out-of-order resolve still
routes correctly.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import tempfile
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tickforge.backtest.engine import BACKTEST_ENGINE_VERSION
from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.types import BAR_SCHEMA, Bar, SymbolInfo, Timeframe
from tickforge.exceptions import OptimizerResumeError
from tickforge.logging import get_logger
from tickforge.optimization.pool_worker import _WorkerResult, init_worker, run_trial
from tickforge.optimization.runner import (
    RunOutcome,
    RunSpec,
    _best_of,
    _is_better,
    _serialise_search_space,
)
from tickforge.optimization.trial import Trial, compute_cache_key

if TYPE_CHECKING:
    from tickforge.data.storage.optimizer_repository import OptimizerRepository
    from tickforge.data.storage.repository import BarRepository
    from tickforge.optimization.optimizer import Optimizer

__all__ = ["PoolOptimizerRunner"]

_log = get_logger(__name__)


class PoolOptimizerRunner:
    """Parallel optimizer-trial executor.

    Constructed once per application; `run()` builds a pool per call,
    so a long-lived `PoolOptimizerRunner` instance can drive
    back-to-back sweeps with different `n_workers`.
    """

    def __init__(
        self,
        *,
        bar_repo: BarRepository,
        optimizer_repo: OptimizerRepository,
        plugin_dir: str | os.PathLike[str],
        engine_version: str = BACKTEST_ENGINE_VERSION,
    ) -> None:
        self._bar_repo = bar_repo
        self._optimizer_repo = optimizer_repo
        self._plugin_dir = str(plugin_dir)
        self._engine_version = engine_version

    # ─── public ─────────────────────────────────────────────────────────

    async def run(
        self,
        spec: RunSpec,
        optimizer: Optimizer,
        *,
        n_workers: int = 4,
        on_trial: Callable[[Trial], None] | None = None,
    ) -> RunOutcome:
        """Execute a fresh optimizer run across `n_workers` processes."""
        if n_workers <= 0:
            raise ValueError(f"PoolOptimizerRunner: n_workers must be > 0, got {n_workers}")
        bars, symbol_info, bars_path = await self._materialise_inputs(spec)
        run_id = await self._optimizer_repo.start_run(
            strategy_name=spec.strategy_cls.__name__,
            strategy_version=spec.strategy_cls.version,
            symbol=spec.symbol,
            method=optimizer.method,
            objective=spec.objective.name,
            start_time=spec.start,
            end_time=spec.end,
            search_space=_serialise_search_space(spec.search_space),
            engine_version=self._engine_version,
        )
        try:
            outcome = await self._drive(
                run_id, spec, optimizer, symbol_info, bars_path, n_workers, on_trial
            )
        except Exception as exc:
            await self._optimizer_repo.finish_run(
                run_id,
                best_params=None,
                best_metrics=None,
                status="failed",
                error_message=str(exc),
            )
            raise
        finally:
            # Drop the bar list reference early — the parquet on disk is
            # the worker's source, so we don't need this in-memory copy
            # after the pool starts.
            del bars
            _cleanup_path(bars_path)
        await self._optimizer_repo.finish_run(
            run_id,
            best_params=outcome.best_trial.params if outcome.best_trial else None,
            best_metrics=outcome.best_trial.metrics if outcome.best_trial else None,
            status="completed",
        )
        return outcome

    async def resume(
        self,
        run_id: int,
        spec: RunSpec,
        optimizer: Optimizer,
        *,
        n_workers: int = 4,
        on_trial: Callable[[Trial], None] | None = None,
    ) -> RunOutcome:
        """Continue an existing run with the pool runner.

        Same version-guard semantics as the sequential runner: a
        strategy_version or engine_version drift hard-fails via
        `OptimizerResumeError` rather than silently mixing pre- and
        post-bump metrics under one `run_id`.
        """
        existing = await self._optimizer_repo.get_run(run_id)
        if existing is None:
            raise OptimizerResumeError(f"optimizer run {run_id} does not exist")
        if existing.strategy_version != spec.strategy_cls.version:
            raise OptimizerResumeError(
                f"strategy version mismatch on run {run_id}: stored "
                f"{existing.strategy_version!r} != current "
                f"{spec.strategy_cls.version!r}."
            )
        if existing.engine_version != self._engine_version:
            raise OptimizerResumeError(
                f"engine version mismatch on run {run_id}: stored "
                f"{existing.engine_version!r} != current "
                f"{self._engine_version!r}."
            )
        bars, symbol_info, bars_path = await self._materialise_inputs(spec)
        prior = await self._optimizer_repo.list_trials(run_id)
        for t in prior:
            if t.is_terminal() and t.objective_value is not None:
                optimizer.record(t.trial_number, t.objective_value)
        try:
            outcome = await self._drive(
                run_id,
                spec,
                optimizer,
                symbol_info,
                bars_path,
                n_workers,
                on_trial,
                prior_trials=prior,
            )
        finally:
            del bars
            _cleanup_path(bars_path)
        await self._optimizer_repo.finish_run(
            run_id,
            best_params=outcome.best_trial.params if outcome.best_trial else None,
            best_metrics=outcome.best_trial.metrics if outcome.best_trial else None,
            status="completed",
        )
        return outcome

    # ─── internals ──────────────────────────────────────────────────────

    async def _materialise_inputs(self, spec: RunSpec) -> tuple[Sequence[Bar], SymbolInfo, Path]:
        """Load bars, fetch symbol metadata, and write a temp parquet
        file the workers will mmap-read on init.

        The temp file lives under the OS temp dir; we delete it in the
        `finally:` block of `run()` / `resume()`. The parquet is
        consciously NOT compressed — workers re-read it once, and
        zstd/snappy adds ~50 ms per worker for no I/O win.
        """
        info = await self._bar_repo.symbol_info(spec.symbol)
        bars_df = await self._bar_repo.get_bars(spec.symbol, Timeframe.S1, spec.start, spec.end)
        path = Path(tempfile.mkstemp(suffix=".parquet", prefix="tv_pool_bars_")[1])
        bars_df.write_parquet(path, compression="uncompressed")
        bars = list(TickAggregator.iter_bars(bars_df))
        del bars_df
        return bars, info, path

    async def _drive(
        self,
        run_id: int,
        spec: RunSpec,
        optimizer: Optimizer,
        symbol_info: SymbolInfo,
        bars_path: Path,
        n_workers: int,
        on_trial: Callable[[Trial], None] | None,
        *,
        prior_trials: Sequence[Trial] = (),
    ) -> RunOutcome:
        """Pool-backed trial loop. Cache hits short-circuit before
        submission so a fully-cached run never spins up a pool."""
        symbol_info_dict = {
            "symbol": symbol_info.symbol,
            "asset_class": symbol_info.asset_class.value,
            "tick_size": symbol_info.tick_size,
            "tick_value": symbol_info.tick_value,
            "currency": symbol_info.currency,
            "description": symbol_info.description,
        }
        best_trial: Trial | None = _best_of(prior_trials)
        completed = sum(1 for t in prior_trials if t.status == "completed")
        cached = sum(1 for t in prior_trials if t.status == "cached")
        failed = sum(1 for t in prior_trials if t.status == "failed")

        loop = asyncio.get_running_loop()
        in_flight: dict[Future[_WorkerResult], _PendingTrial] = {}
        max_in_flight = max(n_workers * 2, 2)

        async def _harvest(fut: Future[_WorkerResult]) -> None:
            nonlocal completed, failed, best_trial
            pending = in_flight.pop(fut)
            wrap = await loop.run_in_executor(None, fut.result)
            trial = await self._persist_completed_or_failed(run_id, pending, wrap, spec)
            optimizer.record(trial.trial_number, trial.objective_value)
            if trial.status == "completed":
                completed += 1
            else:
                failed += 1
            if _is_better(trial, best_trial):
                best_trial = trial
            if on_trial is not None:
                on_trial(trial)

        with _pool(
            n_workers=n_workers,
            bars_path=str(bars_path),
            symbol_info=symbol_info_dict,
            plugin_dir=self._plugin_dir,
        ) as pool:
            while True:
                params = optimizer.next_trial()
                if params is None:
                    break
                trial_number = optimizer.trials_done() - 1

                # Cache hit path: persist a 'cached' trial row and feed
                # the value back to the optimizer immediately. No
                # submit, no future, no worker.
                trial = await self._maybe_cache_hit(run_id, spec, params, trial_number)
                if trial is not None:
                    optimizer.record(trial_number, trial.objective_value)
                    cached += 1
                    if _is_better(trial, best_trial):
                        best_trial = trial
                    if on_trial is not None:
                        on_trial(trial)
                    continue

                # Real trial path: insert 'running' row, submit to pool.
                pending = await self._insert_pending(run_id, spec, params, trial_number)
                fut = pool.submit(
                    run_trial,
                    spec.strategy_cls.__name__,
                    params,
                    spec.initial_cash,
                    spec.close_open_positions_at_end,
                    spec.slippage,
                    spec.commission,
                )
                in_flight[fut] = pending

                # Backpressure: when the window is full, harvest the
                # earliest-completed future before submitting another.
                if len(in_flight) >= max_in_flight:
                    done = await loop.run_in_executor(None, _first_completed, list(in_flight))
                    await _harvest(done)

            # Drain any remaining futures.
            while in_flight:
                done = await loop.run_in_executor(None, _first_completed, list(in_flight))
                await _harvest(done)

        return RunOutcome(
            run_id=run_id,
            n_trials=completed + cached + failed,
            n_completed=completed,
            n_cached=cached,
            n_failed=failed,
            best_trial=best_trial,
        )

    async def _maybe_cache_hit(
        self,
        run_id: int,
        spec: RunSpec,
        params: dict[str, Any],
        trial_number: int,
    ) -> Trial | None:
        """If a completed trial with this cache_key already exists,
        persist a fresh 'cached' row and return the populated Trial.
        Otherwise return None and let the caller submit a real run."""
        cache_key = compute_cache_key(
            strategy_name=spec.strategy_cls.__name__,
            strategy_version=spec.strategy_cls.version,
            symbol=spec.symbol,
            start=spec.start,
            end=spec.end,
            params=params,
            engine_version=self._engine_version,
            initial_cash=spec.initial_cash,
            slippage=spec.slippage,
            commission=spec.commission,
            close_open_positions_at_end=spec.close_open_positions_at_end,
        )
        cached = await self._optimizer_repo.find_cached_trial(cache_key)
        if cached is None:
            return None
        trial = Trial(
            trial_number=trial_number,
            params=params,
            cache_key=cache_key,
            optimizer_run_id=run_id,
            metrics=cached["metrics"] or {},
            objective_value=cached["objective_value"],
            backtest_run_id=cached.get("backtest_run_id"),
            status="cached",
        )
        trial_id = await self._optimizer_repo.insert_trial(run_id, trial)
        await self._optimizer_repo.finish_trial(
            trial_id,
            status="cached",
            metrics=trial.metrics,
            objective_value=trial.objective_value,
            backtest_run_id=trial.backtest_run_id,
        )
        return trial

    async def _insert_pending(
        self,
        run_id: int,
        spec: RunSpec,
        params: dict[str, Any],
        trial_number: int,
    ) -> _PendingTrial:
        cache_key = compute_cache_key(
            strategy_name=spec.strategy_cls.__name__,
            strategy_version=spec.strategy_cls.version,
            symbol=spec.symbol,
            start=spec.start,
            end=spec.end,
            params=params,
            engine_version=self._engine_version,
            initial_cash=spec.initial_cash,
            slippage=spec.slippage,
            commission=spec.commission,
            close_open_positions_at_end=spec.close_open_positions_at_end,
        )
        trial = Trial(
            trial_number=trial_number,
            params=params,
            cache_key=cache_key,
            optimizer_run_id=run_id,
            status="pending",
        )
        trial_id = await self._optimizer_repo.insert_trial(run_id, trial)
        return _PendingTrial(trial=trial, trial_id=trial_id)

    async def _persist_completed_or_failed(
        self,
        run_id: int,
        pending: _PendingTrial,
        wrap: _WorkerResult,
        spec: RunSpec,
    ) -> Trial:
        trial = pending.trial
        if wrap.error_message is not None:
            trial.status = "failed"
            trial.error_message = wrap.error_message
            await self._optimizer_repo.finish_trial(
                pending.trial_id,
                status="failed",
                metrics={},
                objective_value=None,
                error_message=wrap.error_message,
            )
            _log.warning(
                "pool.trial.failed",
                run_id=run_id,
                trial_number=trial.trial_number,
                error=wrap.error_message,
            )
            return trial

        metrics = dict(wrap.metrics)
        metrics.setdefault("final_cash", wrap.final_cash)
        metrics.setdefault("num_trades", float(wrap.trade_count))
        objective_value = spec.objective(metrics)
        backtest_run_id = await self._optimizer_repo.insert_backtest_run(
            strategy_name=spec.strategy_cls.__name__,
            strategy_version=spec.strategy_cls.version,
            symbol=spec.symbol,
            start_time=spec.start,
            end_time=spec.end,
            params=trial.params,
            metrics=metrics,
            status="completed",
        )
        await self._optimizer_repo.finish_trial(
            pending.trial_id,
            status="completed",
            metrics=metrics,
            objective_value=objective_value,
            backtest_run_id=backtest_run_id,
        )
        trial.status = "completed"
        trial.metrics = metrics
        trial.objective_value = objective_value
        trial.backtest_run_id = backtest_run_id
        return trial


# ─── helpers ────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _PendingTrial:
    """Parent-side bookkeeping between `submit` and `_harvest`."""

    trial: Trial
    trial_id: int


@contextmanager
def _pool(
    *,
    n_workers: int,
    bars_path: str,
    symbol_info: dict[str, Any],
    plugin_dir: str,
) -> Iterator[ProcessPoolExecutor]:
    """ProcessPoolExecutor with our `init_worker` wired up.

    Wrapped in a context manager so the pool is unconditionally
    shut down on errors. `max_tasks_per_child` is left at the default
    (no recycling) — workers are cheap to keep alive and recycling
    forces a re-load of the bars parquet on every Nth trial.
    """
    # Always spawn: forking a multi-threaded parent (polars, asyncio, Qt)
    # deadlocks the workers on Linux. macOS and Windows spawn by default.
    pool = ProcessPoolExecutor(
        max_workers=n_workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=init_worker,
        initargs=(bars_path, symbol_info, plugin_dir),
    )
    try:
        yield pool
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _first_completed(futures: list[Future[_WorkerResult]]) -> Future[_WorkerResult]:
    """Block until the first future in the list resolves; return it.

    Lives here as a small helper so we can hand it to
    `loop.run_in_executor` and not block the async loop on
    `concurrent.futures.wait`.
    """
    from concurrent.futures import FIRST_COMPLETED, wait  # noqa: PLC0415

    done, _pending = wait(futures, return_when=FIRST_COMPLETED)
    return next(iter(done))


def _cleanup_path(path: Path) -> None:
    """Best-effort temp file deletion. We never propagate errors here
    — if the OS already cleaned the file (or we never wrote one), the
    rest of the run is unaffected."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        _log.warning("pool.cleanup.failed", path=str(path), error=str(exc))


# Re-export so callers can `from tickforge.optimization.pool_runner import BAR_SCHEMA`
# if they want to write their own bars parquet in tests; otherwise unused at module level.
_ = BAR_SCHEMA
