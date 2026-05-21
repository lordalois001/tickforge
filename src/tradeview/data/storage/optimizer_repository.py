"""OptimizerRepository — write-path for optimizer / trial persistence.

Phase 5b persists three classes of records:

* `backtest_runs` — one row per individual backtest (created on trial
  start, completed on trial finish). Holds the params, the metrics, the
  status, and points back at the run id.
* `optimizer_runs` — one row per launched optimization. Captures the
  search space, the objective name, the engine version, and the best
  params seen so far.
* `optimizer_trials` — one row per trial within an optimizer run, FK to
  both `optimizer_runs` (parent) and `backtest_runs` (its materialised
  backtest). Carries the `cache_key` for content-based lookup.

The repository hides the JSONB serialisation, the cache-key partial
unique index, and the FK orchestration. Higher layers (`OptimizerRunner`)
get back integers for the IDs and `Trial` instances for the rows.

All methods are `async` and acquire pool connections per call. The
caller owns the pool — for the runner that means `BarRepository` and
this repository share a single application-lifetime pool, avoiding the
double-connect cost on a 200-trial sweep.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import asyncpg

from tradeview.exceptions import SymbolNotFoundError
from tradeview.logging import get_logger
from tradeview.optimization.trial import Trial

__all__ = [
    "OptimizerRepository",
    "OptimizerRunRecord",
]

_log = get_logger(__name__)


@dataclass(slots=True)
class OptimizerRunRecord:
    """A persisted optimizer-run row, returned by `get_run` / `start_run`."""

    id: int
    strategy_name: str
    strategy_version: str | None
    symbol: str
    method: str
    objective: str
    start_time: datetime
    end_time: datetime
    search_space: dict[str, Any]
    best_params: dict[str, Any] | None
    best_metrics: dict[str, float | None] | None
    status: str
    engine_version: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class OptimizerRepository:
    """Write-path for optimizer-run + trial persistence.

    Take an `asyncpg.Pool` and route every write through it. The
    repository does NOT own the pool; the caller (typically the runner)
    builds it once and tears it down at application shutdown.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    # ─── optimizer_runs ─────────────────────────────────────────────────

    async def start_run(
        self,
        *,
        strategy_name: str,
        strategy_version: str,
        symbol: str,
        method: str,
        objective: str,
        start_time: datetime,
        end_time: datetime,
        search_space: dict[str, Any],
        engine_version: str,
    ) -> int:
        """Insert a new `optimizer_runs` row with `status='running'`.

        Returns the new row id. The symbol must already be registered
        in `symbols`; missing raises `SymbolNotFoundError` so the
        optimizer never starts without an actionable error.
        """
        symbol_id = await self._symbol_id(symbol)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO optimizer_runs
                    (strategy_name, strategy_version, symbol_id, method, objective,
                     start_time, end_time, search_space, status, engine_version)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, 'running', $9)
                RETURNING id
                """,
                strategy_name,
                strategy_version,
                symbol_id,
                method,
                objective,
                start_time,
                end_time,
                json.dumps(search_space),
                engine_version,
            )
        assert row is not None  # PRIMARY KEY RETURNING always yields a row
        return int(row["id"])

    async def finish_run(
        self,
        run_id: int,
        *,
        best_params: dict[str, Any] | None,
        best_metrics: dict[str, float | None] | None,
        status: str = "completed",
        error_message: str | None = None,
    ) -> None:
        """Mark a run terminal. `status` is 'completed' or 'failed'."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE optimizer_runs
                   SET best_params   = $2::jsonb,
                       best_metrics  = $3::jsonb,
                       status        = $4,
                       error_message = $5,
                       finished_at   = $6
                 WHERE id = $1
                """,
                run_id,
                json.dumps(best_params) if best_params is not None else None,
                json.dumps(best_metrics) if best_metrics is not None else None,
                status,
                error_message,
                datetime.now(tz=UTC),
            )

    async def get_run(self, run_id: int) -> OptimizerRunRecord | None:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT r.id, r.strategy_name, r.strategy_version, s.symbol,
                       r.method, r.objective, r.start_time, r.end_time,
                       r.search_space, r.best_params, r.best_metrics,
                       r.status, r.engine_version, r.error_message,
                       r.created_at, r.finished_at
                  FROM optimizer_runs r
                  JOIN symbols s ON s.id = r.symbol_id
                 WHERE r.id = $1
                """,
                run_id,
            )
        if row is None:
            return None
        return OptimizerRunRecord(
            id=int(row["id"]),
            strategy_name=row["strategy_name"],
            strategy_version=row["strategy_version"],
            symbol=row["symbol"],
            method=row["method"],
            objective=row["objective"],
            start_time=row["start_time"],
            end_time=row["end_time"],
            search_space=_loads(row["search_space"]),
            best_params=_loads(row["best_params"]),
            best_metrics=_loads(row["best_metrics"]),
            status=row["status"],
            engine_version=row["engine_version"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            finished_at=row["finished_at"],
        )

    # ─── optimizer_trials ───────────────────────────────────────────────

    async def insert_trial(
        self,
        run_id: int,
        trial: Trial,
    ) -> int:
        """Insert a fresh trial row in `status='running'`.

        Returns the new trial id. The trial's `optimizer_run_id` is set
        on the `Trial` dataclass in-place for the caller's convenience.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO optimizer_trials
                    (optimizer_run_id, trial_number, params, status, cache_key)
                VALUES ($1, $2, $3::jsonb, 'running', $4)
                RETURNING id
                """,
                run_id,
                trial.trial_number,
                json.dumps(trial.params),
                trial.cache_key,
            )
        assert row is not None
        new_id = int(row["id"])
        trial.optimizer_run_id = run_id
        return new_id

    async def finish_trial(
        self,
        trial_id: int,
        *,
        status: str,
        metrics: dict[str, float | None],
        objective_value: float | None,
        backtest_run_id: int | None = None,
        error_message: str | None = None,
    ) -> None:
        """Mark a trial terminal. `status` ∈ {completed, failed, cached}."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE optimizer_trials
                   SET status          = $2,
                       metrics         = $3::jsonb,
                       objective_value = $4,
                       backtest_run_id = $5,
                       error_message   = $6,
                       finished_at     = $7
                 WHERE id = $1
                """,
                trial_id,
                status,
                json.dumps(metrics),
                objective_value,
                backtest_run_id,
                error_message,
                datetime.now(tz=UTC),
            )

    async def find_cached_trial(
        self,
        cache_key: str,
    ) -> dict[str, Any] | None:
        """Look up a completed trial by `cache_key`.

        Returns the trial's params + metrics + objective_value, or `None`
        if no completed trial with that key exists. Only `status =
        'completed'` rows count — failed retries don't poison the cache.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT params, metrics, objective_value, backtest_run_id
                  FROM optimizer_trials
                 WHERE cache_key = $1 AND status = 'completed'
                 ORDER BY id ASC
                 LIMIT 1
                """,
                cache_key,
            )
        if row is None:
            return None
        return {
            "params": _loads(row["params"]),
            "metrics": _loads(row["metrics"]),
            "objective_value": row["objective_value"],
            "backtest_run_id": row["backtest_run_id"],
        }

    async def list_trials(
        self,
        run_id: int,
    ) -> list[Trial]:
        """Return all trials of a run, oldest first."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT trial_number, params, metrics, objective_value,
                       status, cache_key, backtest_run_id, error_message
                  FROM optimizer_trials
                 WHERE optimizer_run_id = $1
                 ORDER BY trial_number ASC
                """,
                run_id,
            )
        result: list[Trial] = []
        for row in rows:
            metrics_loaded = _loads(row["metrics"]) or {}
            result.append(
                Trial(
                    trial_number=int(row["trial_number"]),
                    params=_loads(row["params"]) or {},
                    cache_key=row["cache_key"] or "",
                    status=row["status"],
                    metrics=metrics_loaded,
                    objective_value=row["objective_value"],
                    error_message=row["error_message"],
                    optimizer_run_id=run_id,
                    backtest_run_id=row["backtest_run_id"],
                )
            )
        return result

    # ─── backtest_runs (one per trial) ──────────────────────────────────

    async def insert_backtest_run(
        self,
        *,
        strategy_name: str,
        strategy_version: str,
        symbol: str,
        start_time: datetime,
        end_time: datetime,
        params: dict[str, Any],
        metrics: dict[str, float | None],
        status: str = "completed",
        error_message: str | None = None,
    ) -> int:
        """Insert a fully-realised backtest row. Returns its id.

        The optimizer typically calls this on trial completion and uses
        the returned id as `optimizer_trials.backtest_run_id`. A
        cached-trial path does NOT create a new backtest row — it
        re-uses the cached trial's existing pointer.
        """
        symbol_id = await self._symbol_id(symbol)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO backtest_runs
                    (strategy_name, strategy_version, symbol_id,
                     start_time, end_time, params, metrics, status, error_message,
                     finished_at)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8, $9, $10)
                RETURNING id
                """,
                strategy_name,
                strategy_version,
                symbol_id,
                start_time,
                end_time,
                json.dumps(params),
                json.dumps(metrics),
                status,
                error_message,
                datetime.now(tz=UTC),
            )
        assert row is not None
        return int(row["id"])

    # ─── internals ──────────────────────────────────────────────────────

    async def _symbol_id(self, symbol: str) -> int:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT id FROM symbols WHERE symbol = $1", symbol)
        if row is None:
            raise SymbolNotFoundError(symbol)
        return int(row["id"])


def _loads(v: Any) -> Any:
    """Defensive JSONB → Python: accept both str and pre-decoded values.

    asyncpg with default config returns JSONB as text; some setups
    register a json codec that decodes inline. We tolerate both so the
    repository works regardless of pool configuration.
    """
    if v is None:
        return None
    if isinstance(v, str):
        return json.loads(v)
    return v
