"""Sequential `OptimizerRunner` — orchestrates trial execution.

This is the single-process scaffolding for Phase 5b. The runner owns
the iteration over an `Optimizer`'s `next_trial()` stream, runs each
trial through the backtest engine, persists the result via
`OptimizerRepository`, and feeds the objective value back to the
optimizer for adaptive samplers (Bayesian) to learn from.

Parallelisation lives in a separate module (`pool_runner.py`, Phase
5b-d/e). Splitting the two keeps the sequential path testable in
isolation — we want `tracemalloc` baselines that prove no leak in the
single-process loop before any pool / pickle / worker-lifecycle code
enters the picture.

## Memory discipline

The runner is built around one rule: a `BacktestResult` lives for the
duration of a single trial and nothing else. After metric extraction
the result is dropped on the next iteration; we never accumulate a
list of `BacktestResult` objects (they carry `EventLog` + equity
curves which are tens of MB on a year-long run).

The `Trial` records we DO keep contain only the small metrics dict +
objective value + status; the entire equity curve, event log, and
indicator cache are intentionally absent.

Bars are fetched **once** before the trial loop starts and reused for
every trial. Re-fetching per trial would re-allocate the bar DataFrame
hundreds of times and turn a 2-minute sweep into 30 minutes — and
worse, it would let DB pool spikes mask a real leak in tracemalloc.

## Cache hits and the replay caveat

When a trial's `cache_key` matches a previously-completed trial, we
persist a new `optimizer_trials` row with `status='cached'`, the same
metrics, and the *original* trial's `backtest_run_id`. We do NOT run
the engine. As a consequence, the cached row's `event_log` is the
original run's, not a freshly-generated one — the UI must surface
this state so "Show in Replay" doesn't silently open the wrong
EventLog (plan adjustment #1).

## Resume contract

Resuming an existing `optimizer_runs` row is allowed only when:

* `strategy_version` matches the strategy currently registered under
  `strategy_name`, AND
* `engine_version` matches `BACKTEST_ENGINE_VERSION`.

Any drift hard-fails via `OptimizerResumeError`. Continuing across a
version bump would silently mix pre- and post-bump metrics under one
`run_id`, which makes the leaderboard meaningless (plan adjustment #2).
"""

from __future__ import annotations

import dataclasses
import gc
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from tradeview.backtest.commission import CommissionModel
from tradeview.backtest.engine import BACKTEST_ENGINE_VERSION, BacktestEngine
from tradeview.backtest.slippage import SlippageModel
from tradeview.data.aggregation.tick_aggregator import TickAggregator
from tradeview.data.types import Bar, SymbolInfo, Timeframe
from tradeview.exceptions import OptimizerResumeError
from tradeview.logging import get_logger
from tradeview.optimization.trial import Trial, compute_cache_key

if TYPE_CHECKING:
    from tradeview.data.storage.optimizer_repository import OptimizerRepository
    from tradeview.data.storage.repository import BarRepository
    from tradeview.optimization.objective import Objective
    from tradeview.optimization.optimizer import Optimizer
    from tradeview.optimization.search_space import SearchSpace
    from tradeview.strategy.base import Strategy

__all__ = ["OptimizerRunner", "RunOutcome", "RunSpec"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RunSpec:
    """Everything `OptimizerRunner.run` needs that isn't optimizer state.

    Frozen because the cache-key derivation must see immutable values;
    a mutable spec could drift mid-run and produce mismatched keys.
    """

    strategy_cls: type[Strategy]
    symbol: str
    start: datetime
    end: datetime
    search_space: SearchSpace
    objective: Objective
    initial_cash: float = 100_000.0
    slippage: SlippageModel | None = None
    commission: CommissionModel | None = None
    close_open_positions_at_end: bool = True


@dataclass(slots=True)
class RunOutcome:
    """Compact summary of a finished optimizer run.

    All counts add up: `n_trials == n_completed + n_cached + n_failed`.
    `best_trial` is the highest-objective completed-or-cached trial, or
    `None` if every trial failed / produced an inadmissible value.
    """

    run_id: int
    n_trials: int
    n_completed: int
    n_cached: int
    n_failed: int
    best_trial: Trial | None


class OptimizerRunner:
    """Sequential optimizer-trial executor.

    Construct with the two repositories the runner writes to and a
    `BacktestEngine`. `run()` fetches bars, starts an `optimizer_runs`
    row, then drains the optimizer until `next_trial()` returns `None`.
    """

    def __init__(
        self,
        *,
        bar_repo: BarRepository,
        optimizer_repo: OptimizerRepository,
        engine: BacktestEngine | None = None,
        engine_version: str = BACKTEST_ENGINE_VERSION,
    ) -> None:
        self._bar_repo = bar_repo
        self._optimizer_repo = optimizer_repo
        self._engine = engine if engine is not None else BacktestEngine(repo=bar_repo)
        self._engine_version = engine_version

    # ─── public ─────────────────────────────────────────────────────────

    async def run(
        self,
        spec: RunSpec,
        optimizer: Optimizer,
        *,
        on_trial: Callable[[Trial], None] | None = None,
    ) -> RunOutcome:
        """Execute a fresh optimizer run end-to-end.

        Inserts a new `optimizer_runs` row in `status='running'`, drains
        `optimizer.next_trial()` until exhausted (or `None`), and marks
        the run terminal. `on_trial` is invoked synchronously after each
        terminal trial — the UI uses it for live progress updates.

        Returns a `RunOutcome` with compact counters and the best trial.
        """
        bars, symbol_info = await self._fetch_inputs(spec)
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
            outcome = await self._drive(run_id, spec, optimizer, bars, symbol_info, on_trial)
        except Exception as exc:
            await self._optimizer_repo.finish_run(
                run_id,
                best_params=None,
                best_metrics=None,
                status="failed",
                error_message=str(exc),
            )
            raise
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
        on_trial: Callable[[Trial], None] | None = None,
    ) -> RunOutcome:
        """Continue an existing `optimizer_runs` row.

        Verifies that strategy_version and engine_version still match
        the on-disk record. Mismatch raises `OptimizerResumeError` —
        silently continuing across a version bump would corrupt the
        leaderboard. Already-completed trials are loaded and `record()`
        is invoked for each so adaptive samplers re-learn the
        landscape; their `trial_number`s are NOT re-emitted.
        """
        existing = await self._optimizer_repo.get_run(run_id)
        if existing is None:
            raise OptimizerResumeError(f"optimizer run {run_id} does not exist")
        if existing.strategy_version != spec.strategy_cls.version:
            raise OptimizerResumeError(
                f"strategy version mismatch on run {run_id}: stored "
                f"{existing.strategy_version!r} != current "
                f"{spec.strategy_cls.version!r}. Bump the strategy version "
                f"or start a new optimizer run; mixing pre- and post-bump "
                f"metrics under one run_id would corrupt the leaderboard."
            )
        if existing.engine_version != self._engine_version:
            raise OptimizerResumeError(
                f"engine version mismatch on run {run_id}: stored "
                f"{existing.engine_version!r} != current "
                f"{self._engine_version!r}. Start a new optimizer run."
            )
        bars, symbol_info = await self._fetch_inputs(spec)
        prior = await self._optimizer_repo.list_trials(run_id)
        # Replay completed/cached trials into the optimizer so a fresh
        # Bayesian instance has the same observation set. We do not
        # re-emit their trial_numbers — the optimizer's own counter
        # advances naturally as next_trial() is called below.
        for t in prior:
            if t.is_terminal() and t.objective_value is not None:
                optimizer.record(t.trial_number, t.objective_value)
        outcome = await self._drive(
            run_id, spec, optimizer, bars, symbol_info, on_trial, prior_trials=prior
        )
        await self._optimizer_repo.finish_run(
            run_id,
            best_params=outcome.best_trial.params if outcome.best_trial else None,
            best_metrics=outcome.best_trial.metrics if outcome.best_trial else None,
            status="completed",
        )
        return outcome

    # ─── internals ──────────────────────────────────────────────────────

    async def _fetch_inputs(self, spec: RunSpec) -> tuple[Sequence[Bar], SymbolInfo]:
        """Load bars + symbol metadata once for the entire run.

        The bar list is materialised eagerly (list of `Bar` dataclasses)
        so the engine sees a stable sequence without re-iterating the
        Polars DataFrame on every trial.
        """
        info = await self._bar_repo.symbol_info(spec.symbol)
        bars_df = await self._bar_repo.get_bars(spec.symbol, Timeframe.S1, spec.start, spec.end)
        bars = list(TickAggregator.iter_bars(bars_df))
        # Drop the DataFrame reference — bars are now the slim Sequence.
        del bars_df
        return bars, info

    async def _drive(
        self,
        run_id: int,
        spec: RunSpec,
        optimizer: Optimizer,
        bars: Sequence[Bar],
        symbol_info: SymbolInfo,
        on_trial: Callable[[Trial], None] | None,
        *,
        prior_trials: Sequence[Trial] = (),
    ) -> RunOutcome:
        """Run the trial loop. Pure post-`start_run`, pre-`finish_run` work."""
        best_trial: Trial | None = _best_of(prior_trials)
        completed = sum(1 for t in prior_trials if t.status == "completed")
        cached = sum(1 for t in prior_trials if t.status == "cached")
        failed = sum(1 for t in prior_trials if t.status == "failed")

        # The optimizer's trial_number is the count of next_trial() calls
        # that returned a real dict; resume advances it past prior trials.
        while True:
            params = optimizer.next_trial()
            if params is None:
                break
            trial_number = optimizer.trials_done() - 1
            trial = await self._execute_one(run_id, spec, bars, symbol_info, params, trial_number)
            optimizer.record(trial_number, trial.objective_value)
            if trial.status == "completed":
                completed += 1
            elif trial.status == "cached":
                cached += 1
            else:
                failed += 1
            if _is_better(trial, best_trial):
                best_trial = trial
            if on_trial is not None:
                on_trial(trial)
            # Memory hygiene: encourage the GC to reclaim the
            # BacktestResult cycle (broker → ctx → broker callback) that
            # the engine builds afresh each trial. Without this, the
            # generation-1 collector lets references age long enough to
            # add up across a 200-trial sweep on a constrained machine.
            gc.collect()

        return RunOutcome(
            run_id=run_id,
            n_trials=completed + cached + failed,
            n_completed=completed,
            n_cached=cached,
            n_failed=failed,
            best_trial=best_trial,
        )

    async def _execute_one(
        self,
        run_id: int,
        spec: RunSpec,
        bars: Sequence[Bar],
        symbol_info: SymbolInfo,
        params: dict[str, Any],
        trial_number: int,
    ) -> Trial:
        """Run one trial. Persists the trial row and returns the populated
        `Trial` dataclass (without any heavy `BacktestResult` reference)."""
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
        )

        # Fast path: content-key cache hit. Persist a fresh trial row
        # in 'cached' state pointing at the original backtest_run_id,
        # don't touch the engine.
        cached = await self._optimizer_repo.find_cached_trial(cache_key)
        if cached is not None:
            trial.metrics = cached["metrics"] or {}
            trial.objective_value = cached["objective_value"]
            trial.backtest_run_id = cached.get("backtest_run_id")
            trial.status = "cached"
            trial_id = await self._optimizer_repo.insert_trial(run_id, trial)
            await self._optimizer_repo.finish_trial(
                trial_id,
                status="cached",
                metrics=trial.metrics,
                objective_value=trial.objective_value,
                backtest_run_id=trial.backtest_run_id,
            )
            return trial

        # Persist 'running' first so a crash mid-trial leaves an
        # auditable row instead of a phantom trial_number gap.
        trial_id = await self._optimizer_repo.insert_trial(run_id, trial)

        try:
            strategy = spec.strategy_cls.from_params(params)
            result = self._engine.run_with_bars(
                strategy=strategy,
                bars=bars,
                symbol_info=symbol_info,
                initial_cash=spec.initial_cash,
                slippage=spec.slippage,
                commission=spec.commission,
                close_open_positions_at_end=spec.close_open_positions_at_end,
            )
        except Exception as exc:
            trial.status = "failed"
            trial.error_message = f"{type(exc).__name__}: {exc}"
            await self._optimizer_repo.finish_trial(
                trial_id,
                status="failed",
                metrics={},
                objective_value=None,
                error_message=trial.error_message,
            )
            _log.warning(
                "optimizer.trial.failed",
                run_id=run_id,
                trial_number=trial_number,
                error=trial.error_message,
            )
            return trial

        # Extract only what we keep — metrics dict, final_cash, num_trades.
        # The `BacktestResult` (with its EventLog, equity DataFrame, and
        # IndicatorCache) is dropped on the next iteration.
        # inf / nan (e.g. profit factor without losers) must not win or be stored.
        metrics = {
            k: None if v is not None and not math.isfinite(v) else v
            for k, v in result.metrics.items()
        }
        metrics.setdefault("final_cash", result.final_cash)
        metrics.setdefault("num_trades", float(len(result.trades)))
        objective_value = spec.objective(metrics)

        backtest_run_id = await self._optimizer_repo.insert_backtest_run(
            strategy_name=spec.strategy_cls.__name__,
            strategy_version=spec.strategy_cls.version,
            symbol=spec.symbol,
            start_time=spec.start,
            end_time=spec.end,
            params=params,
            metrics=metrics,
            status="completed",
        )
        await self._optimizer_repo.finish_trial(
            trial_id,
            status="completed",
            metrics=metrics,
            objective_value=objective_value,
            backtest_run_id=backtest_run_id,
        )
        trial.status = "completed"
        trial.metrics = metrics
        trial.objective_value = objective_value
        trial.backtest_run_id = backtest_run_id
        # Explicit drop helps the cyclic GC catch the (broker ↔ ctx)
        # cycle on the next gc.collect() call in the driver loop.
        del result
        del strategy
        return trial


# ─── helpers ────────────────────────────────────────────────────────────────


def _is_better(candidate: Trial, current_best: Trial | None) -> bool:
    """Higher objective_value wins. `None` values lose to anything finite."""
    if candidate.objective_value is None:
        return False
    if current_best is None or current_best.objective_value is None:
        return True
    return candidate.objective_value > current_best.objective_value


def _best_of(trials: Sequence[Trial]) -> Trial | None:
    """Return the best terminal trial in `trials`, or None."""
    best: Trial | None = None
    for t in trials:
        if t.is_terminal() and _is_better(t, best):
            best = t
    return best


def _serialise_search_space(space: SearchSpace) -> dict[str, Any]:
    """Render a `SearchSpace` to a JSON-friendly dict for `optimizer_runs.search_space`.

    The repository persists the dict as JSONB. We only need enough
    information to debug a row by eye — full reconstruction of the
    `SearchSpace` object isn't required (the GUI never reads it back as
    Python, it shows the dict directly).
    """
    ranges_dict: dict[str, Any] = {}
    for name, rng in space.ranges.items():
        d = dataclasses.asdict(rng)
        d["type"] = type(rng).__name__
        ranges_dict[name] = d
    return {"strategy_name": space.strategy_name, "ranges": ranges_dict}
