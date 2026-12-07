"""Integration tests for `OptimizerRepository` against TimescaleDB.

Verifies the CRUD path Phase 5b's runner relies on:

* `start_run` / `finish_run` — happy path + status transitions
* `insert_trial` / `finish_trial` — including the failed-trial retry
  pattern (failed + completed with same cache_key coexist)
* `find_cached_trial` — only returns `status='completed'` rows
* `list_trials` — ordered by `trial_number`
* `insert_backtest_run` — round-trips JSON params + metrics
* `_symbol_id` — raises `SymbolNotFoundError` with actionable message
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime

import asyncpg
import psycopg
import pytest

from tickforge.config import get_settings
from tickforge.data.storage.optimizer_repository import OptimizerRepository
from tickforge.exceptions import SymbolNotFoundError
from tickforge.optimization.trial import Trial

pytestmark = pytest.mark.integration


@pytest.fixture
def clean_optimizer_tables(raw_conn: psycopg.Connection) -> Generator[None, None, None]:
    with raw_conn.cursor() as cur:
        cur.execute(
            "TRUNCATE TABLE optimizer_trials, optimizer_runs, backtest_runs, symbols "
            "RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture
def _es_symbol(raw_conn: psycopg.Connection, clean_optimizer_tables: None) -> int:
    with raw_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol, asset_class, tick_size, tick_value) "
            "VALUES ('ES', 'future', 0.25, 12.50) RETURNING id"
        )
        row = cur.fetchone()
        assert row is not None
        return int(row[0])


@pytest.fixture
async def opt_repo() -> AsyncGenerator[OptimizerRepository, None]:
    s = get_settings()
    pool = await asyncpg.create_pool(dsn=s.database.dsn, min_size=1, max_size=2)
    assert pool is not None
    try:
        yield OptimizerRepository(pool)
    finally:
        await pool.close()


# ─── start / finish run ─────────────────────────────────────────────────────


async def test_start_run_returns_id_and_inserts_running_row(
    opt_repo: OptimizerRepository,
    _es_symbol: int,
    raw_conn: psycopg.Connection,
) -> None:
    run_id = await opt_repo.start_run(
        strategy_name="MyStrat",
        strategy_version="0.1.0",
        symbol="ES",
        method="grid",
        objective="sharpe",
        start_time=datetime(2024, 1, 1, tzinfo=UTC),
        end_time=datetime(2024, 2, 1, tzinfo=UTC),
        search_space={"fast": [5, 10, 15]},
        engine_version="1.0",
    )
    assert run_id > 0

    rec = await opt_repo.get_run(run_id)
    assert rec is not None
    assert rec.status == "running"
    assert rec.engine_version == "1.0"
    assert rec.symbol == "ES"
    assert rec.search_space == {"fast": [5, 10, 15]}


async def test_start_run_unknown_symbol_raises(
    opt_repo: OptimizerRepository,
    clean_optimizer_tables: None,
) -> None:
    with pytest.raises(SymbolNotFoundError):
        await opt_repo.start_run(
            strategy_name="X",
            strategy_version="0.1.0",
            symbol="UNREGISTERED",
            method="grid",
            objective="sharpe",
            start_time=datetime(2024, 1, 1, tzinfo=UTC),
            end_time=datetime(2024, 2, 1, tzinfo=UTC),
            search_space={},
            engine_version="1.0",
        )


async def test_finish_run_marks_completed_and_records_best(
    opt_repo: OptimizerRepository,
    _es_symbol: int,
) -> None:
    run_id = await opt_repo.start_run(
        strategy_name="X",
        strategy_version="0.1.0",
        symbol="ES",
        method="grid",
        objective="sharpe",
        start_time=datetime(2024, 1, 1, tzinfo=UTC),
        end_time=datetime(2024, 2, 1, tzinfo=UTC),
        search_space={},
        engine_version="1.0",
    )
    await opt_repo.finish_run(
        run_id,
        best_params={"fast": 10, "slow": 30},
        best_metrics={"sharpe": 1.42, "calmar": None},
    )
    rec = await opt_repo.get_run(run_id)
    assert rec is not None
    assert rec.status == "completed"
    assert rec.best_params == {"fast": 10, "slow": 30}
    assert rec.best_metrics == {"sharpe": 1.42, "calmar": None}
    assert rec.finished_at is not None


# ─── trial CRUD ─────────────────────────────────────────────────────────────


async def _start_run(opt_repo: OptimizerRepository) -> int:
    return await opt_repo.start_run(
        strategy_name="X",
        strategy_version="0.1.0",
        symbol="ES",
        method="grid",
        objective="sharpe",
        start_time=datetime(2024, 1, 1, tzinfo=UTC),
        end_time=datetime(2024, 2, 1, tzinfo=UTC),
        search_space={},
        engine_version="1.0",
    )


async def test_insert_and_finish_trial_round_trips(
    opt_repo: OptimizerRepository,
    _es_symbol: int,
) -> None:
    run_id = await _start_run(opt_repo)
    trial = Trial(trial_number=0, params={"fast": 5}, cache_key="K1")
    trial_id = await opt_repo.insert_trial(run_id, trial)
    assert trial.optimizer_run_id == run_id

    await opt_repo.finish_trial(
        trial_id,
        status="completed",
        metrics={"sharpe": 0.7},
        objective_value=0.7,
    )

    trials = await opt_repo.list_trials(run_id)
    assert len(trials) == 1
    t = trials[0]
    assert t.status == "completed"
    assert t.objective_value == 0.7
    assert t.metrics == {"sharpe": 0.7}
    assert t.cache_key == "K1"


async def test_find_cached_trial_returns_completed_only(
    opt_repo: OptimizerRepository,
    _es_symbol: int,
) -> None:
    run_id = await _start_run(opt_repo)
    # Failed trial with key="X" — must NOT be served as cache.
    failed = Trial(trial_number=0, params={"a": 1}, cache_key="X")
    fid = await opt_repo.insert_trial(run_id, failed)
    await opt_repo.finish_trial(
        fid,
        status="failed",
        metrics={},
        objective_value=None,
        error_message="boom",
    )

    # No cache hit yet — failed doesn't count.
    assert await opt_repo.find_cached_trial("X") is None

    # Completed with same key — now hits.
    ok = Trial(trial_number=1, params={"a": 1}, cache_key="X")
    okid = await opt_repo.insert_trial(run_id, ok)
    await opt_repo.finish_trial(
        okid,
        status="completed",
        metrics={"sharpe": 1.1},
        objective_value=1.1,
    )
    hit = await opt_repo.find_cached_trial("X")
    assert hit is not None
    assert hit["objective_value"] == 1.1
    assert hit["metrics"] == {"sharpe": 1.1}
    assert hit["params"] == {"a": 1}


async def test_list_trials_orders_by_trial_number(
    opt_repo: OptimizerRepository,
    _es_symbol: int,
) -> None:
    run_id = await _start_run(opt_repo)
    # Insert out of natural order; expect sorted output.
    for n in [2, 0, 1]:
        t = Trial(trial_number=n, params={"n": n}, cache_key=f"K{n}")
        tid = await opt_repo.insert_trial(run_id, t)
        await opt_repo.finish_trial(
            tid,
            status="completed",
            metrics={"sharpe": float(n)},
            objective_value=float(n),
        )
    trials = await opt_repo.list_trials(run_id)
    assert [t.trial_number for t in trials] == [0, 1, 2]


# ─── backtest_runs ──────────────────────────────────────────────────────────


async def test_insert_backtest_run_json_round_trip(
    opt_repo: OptimizerRepository,
    _es_symbol: int,
    raw_conn: psycopg.Connection,
) -> None:
    bt_id = await opt_repo.insert_backtest_run(
        strategy_name="X",
        strategy_version="0.1.0",
        symbol="ES",
        start_time=datetime(2024, 1, 1, tzinfo=UTC),
        end_time=datetime(2024, 2, 1, tzinfo=UTC),
        params={"fast": 10, "slow": 30},
        metrics={"sharpe": 1.42, "calmar": None, "num_trades": 117.0},
    )
    with raw_conn.cursor() as cur:
        cur.execute(
            "SELECT params->>'fast', metrics->>'sharpe', metrics->'calmar' "
            "FROM backtest_runs WHERE id = %s",
            (bt_id,),
        )
        row = cur.fetchone()
    assert row == ("10", "1.42", None)
