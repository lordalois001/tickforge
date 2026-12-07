"""Integration test for `PoolOptimizerRunner`.

Slow-marked because it spawns real worker processes and stubbed-repo
trial-loop work, but it does NOT touch TimescaleDB -- the repos are
the same in-memory stubs the sequential `test_optimizer_runner_memory`
test uses, plus a parquet file the workers read on init.

What this exercises that the unit tests cannot:

* Cross-process strategy lookup via `Registry.scan(plugin_dir)` on
  the worker side. We write a small strategy file to a tmpdir, point
  the runner at it, and assert the worker actually loads + runs it.
* Pickle compatibility of `slippage` / `commission` model instances
  through `pool.submit(...)` arguments.
* Backpressure: with `n_workers=2` and ~10 trials, the sliding
  window engages so the harvest loop is exercised.
* Worker error path: a strategy that raises in `from_params` should
  surface as a failed trial with the traceback in `error_message`,
  not as a parent-side crash.

We also run a memory baseline at 50 trials x 4 workers and assert
the parent's RSS does not balloon when the pool runs to completion.
The per-worker RSS isn't checked here -- that's a Phase-7 perf job.
"""

from __future__ import annotations

import gc
import textwrap
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import psutil
import pytest

from tickforge.data.storage.optimizer_repository import OptimizerRunRecord
from tickforge.data.types import BAR_SCHEMA, AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.optimization.objective import MetricObjective
from tickforge.optimization.optimizer import GridSearchOptimizer
from tickforge.optimization.pool_runner import PoolOptimizerRunner
from tickforge.optimization.runner import RunSpec
from tickforge.optimization.search_space import IntRange, SearchSpace
from tickforge.optimization.trial import Trial

# ─── stubs ──────────────────────────────────────────────────────────────────


def _make_bars(n: int = 600) -> list[Bar]:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        Bar(
            symbol="NQ_100",
            timeframe=Timeframe.S1,
            time=t0 + timedelta(seconds=i),
            open=100.0,
            high=100.5,
            low=99.5,
            close=100.0 + (i % 10) * 0.05,
            volume=10,
            tick_count=2,
            buy_volume=None,
            sell_volume=None,
            vwap=100.0,
        )
        for i in range(n)
    ]


class _StubBarRepo:
    def __init__(self) -> None:
        self.bars = _make_bars()

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        return SymbolInfo(
            symbol="NQ_100",
            asset_class=AssetClass.FUTURE,
            tick_size=0.25,
            tick_value=5.0,
            currency="USD",
            description="Test",
        )

    async def get_bars(
        self, symbol: str, tf: Timeframe, start: datetime, end: datetime
    ) -> pl.DataFrame:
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
            for b in self.bars
        ]
        return pl.DataFrame(rows, schema=BAR_SCHEMA)


class _StubOptRepo:
    def __init__(self) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.trials: dict[int, dict[str, Any]] = {}
        self.backtests: dict[int, dict[str, Any]] = {}
        self.cache_table: dict[str, dict[str, Any]] = {}
        self._next_run = 1
        self._next_trial = 1
        self._next_bt = 1

    async def start_run(self, **kwargs: Any) -> int:
        run_id = self._next_run
        self._next_run += 1
        self.runs[run_id] = {**kwargs, "status": "running"}
        return run_id

    async def finish_run(self, run_id: int, **kwargs: Any) -> None:
        self.runs[run_id].update(kwargs)

    async def get_run(self, run_id: int) -> OptimizerRunRecord | None:
        return None

    async def insert_trial(self, run_id: int, trial: Trial) -> int:
        tid = self._next_trial
        self._next_trial += 1
        self.trials[tid] = {
            "run_id": run_id,
            "trial_number": trial.trial_number,
            "params": trial.params,
            "cache_key": trial.cache_key,
            "status": "running",
        }
        return tid

    async def finish_trial(self, trial_id: int, **kwargs: Any) -> None:
        self.trials[trial_id].update(kwargs)
        row = self.trials[trial_id]
        if row.get("status") == "completed":
            self.cache_table[row["cache_key"]] = {
                "params": row["params"],
                "metrics": kwargs.get("metrics"),
                "objective_value": kwargs.get("objective_value"),
                "backtest_run_id": kwargs.get("backtest_run_id"),
            }

    async def find_cached_trial(self, cache_key: str) -> dict[str, Any] | None:
        return self.cache_table.get(cache_key)

    async def insert_backtest_run(self, **kwargs: Any) -> int:
        bid = self._next_bt
        self._next_bt += 1
        self.backtests[bid] = kwargs
        return bid

    async def list_trials(self, run_id: int) -> list[Trial]:
        return []


# ─── fixture: write a discoverable strategy to a tmpdir ────────────────────


_STRATEGY_SOURCE = textwrap.dedent(
    '''
    """Tiny no-trade strategy used by the pool integration test.

    Must NOT start with an underscore -- `Registry.scan` skips those.
    """
    from tickforge.strategy.base import Strategy
    from tickforge.optimization.params import IntParam
    from tickforge.data.types import Timeframe


    class PoolTestStrategy(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M5,)
        period = IntParam(default=1, low=1, high=200, step=1)

        def on_bar(self, ctx, bar) -> None:
            pass
    '''
).strip()


@pytest.fixture
def plugin_dir(tmp_path: Path) -> Path:
    """Write a single discoverable strategy file to a tmpdir and
    return the directory path."""
    d = tmp_path / "strategies"
    d.mkdir()
    (d / "pool_test_strategy.py").write_text(_STRATEGY_SOURCE)
    return d


def _spec_for(strategy_cls: type, start: datetime, end: datetime) -> RunSpec:
    space = SearchSpace.from_strategy(strategy_cls, overrides={"period": IntRange(1, 10, step=1)})
    return RunSpec(
        strategy_cls=strategy_cls,
        symbol="NQ_100",
        start=start,
        end=end,
        search_space=space,
        objective=MetricObjective("final_cash", name="final_cash"),
        initial_cash=100_000.0,
    )


# ─── strategy loader (parent side) ──────────────────────────────────────────


def _load_strategy_from_plugin_dir(plugin_dir: Path, name: str) -> type:
    """Mirror what the worker does, on the parent side, so we can pass
    the class to `RunSpec`. In production code the GUI does this once."""
    from tickforge.discovery.registry import Registry  # noqa: PLC0415

    result = Registry().scan(strategies_dir=plugin_dir)
    for cls in result.strategies.values():
        if cls.__name__ == name:
            return cls
    raise AssertionError(
        f"strategy {name!r} not found in {plugin_dir}; "
        f"got {sorted(result.strategies)}; errors: {result.errors}"
    )


# ─── tests ──────────────────────────────────────────────────────────────────


@pytest.mark.slow
async def test_pool_run_drains_grid_via_workers(plugin_dir: Path) -> None:
    """End-to-end pool run: 10 trials, 2 workers, asserts all complete
    through the worker path and the parent persists each one."""
    bar_repo = _StubBarRepo()
    opt_repo = _StubOptRepo()
    strategy_cls = _load_strategy_from_plugin_dir(plugin_dir, "PoolTestStrategy")
    runner = PoolOptimizerRunner(
        bar_repo=bar_repo,  # type: ignore[arg-type]
        optimizer_repo=opt_repo,  # type: ignore[arg-type]
        plugin_dir=plugin_dir,
    )
    spec = _spec_for(
        strategy_cls,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 2, tzinfo=UTC),
    )
    optimizer = GridSearchOptimizer(spec.search_space)
    outcome = await runner.run(spec, optimizer, n_workers=2)
    assert outcome.n_completed == 10
    assert outcome.n_cached == 0
    assert outcome.n_failed == 0
    assert outcome.best_trial is not None
    # Each completed trial got a backtest_runs row in the parent.
    assert len(opt_repo.backtests) == 10


@pytest.mark.slow
async def test_pool_cache_hit_short_circuits_pool(plugin_dir: Path) -> None:
    """Second run with identical spec must hit the cache for every trial
    and skip the pool entirely. Parent persists 'cached' rows but
    inserts no new backtest_runs."""
    bar_repo = _StubBarRepo()
    opt_repo = _StubOptRepo()
    strategy_cls = _load_strategy_from_plugin_dir(plugin_dir, "PoolTestStrategy")
    runner = PoolOptimizerRunner(
        bar_repo=bar_repo,  # type: ignore[arg-type]
        optimizer_repo=opt_repo,  # type: ignore[arg-type]
        plugin_dir=plugin_dir,
    )
    spec = _spec_for(
        strategy_cls,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 2, tzinfo=UTC),
    )
    await runner.run(spec, GridSearchOptimizer(spec.search_space), n_workers=2)
    bt_after_first = len(opt_repo.backtests)
    second = await runner.run(spec, GridSearchOptimizer(spec.search_space), n_workers=2)
    assert second.n_completed == 0
    assert second.n_cached == 10
    assert second.n_failed == 0
    # No new backtest_runs rows on the cached path.
    assert len(opt_repo.backtests) == bt_after_first


@pytest.mark.slow
async def test_pool_memory_baseline_50_trials_4_workers(plugin_dir: Path) -> None:
    """Pool-side memory baseline. The parent should NOT balloon when
    50 trials are processed by 4 workers; tracemalloc on the parent
    side proves no leak in the harvest / persist code path."""
    bar_repo = _StubBarRepo()
    opt_repo = _StubOptRepo()
    strategy_cls = _load_strategy_from_plugin_dir(plugin_dir, "PoolTestStrategy")
    runner = PoolOptimizerRunner(
        bar_repo=bar_repo,  # type: ignore[arg-type]
        optimizer_repo=opt_repo,  # type: ignore[arg-type]
        plugin_dir=plugin_dir,
    )
    # Widen the search space to 50 trials.
    space = SearchSpace.from_strategy(strategy_cls, overrides={"period": IntRange(1, 50, step=1)})
    spec = RunSpec(
        strategy_cls=strategy_cls,
        symbol="NQ_100",
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        search_space=space,
        objective=MetricObjective("final_cash", name="final_cash"),
        initial_cash=100_000.0,
    )

    process = psutil.Process()
    gc.collect()
    baseline_rss_mb = process.memory_info().rss / 1024 / 1024
    tracemalloc.start()

    outcome = await runner.run(spec, GridSearchOptimizer(space), n_workers=4)

    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    final_rss_mb = process.memory_info().rss / 1024 / 1024
    peak_mb = peak / 1024 / 1024
    rss_growth_mb = final_rss_mb - baseline_rss_mb

    print(
        f"\n[pool-baseline] baseline_rss={baseline_rss_mb:.1f}MB "
        f"final_rss={final_rss_mb:.1f}MB rss_growth={rss_growth_mb:.1f}MB "
        f"parent_tracemalloc_peak={peak_mb:.2f}MB "
        f"trials={outcome.n_completed} workers=4"
    )

    assert outcome.n_completed == 50
    assert outcome.n_failed == 0

    # Generous parent-side budget: 200 MB. Workers have their own
    # RSS; we only track the parent here. A leaky harvest loop would
    # blow past this within 50 trials.
    assert rss_growth_mb < 200, (
        f"parent RSS grew {rss_growth_mb:.1f} MB over 50 trials x 4 workers "
        f"(baseline {baseline_rss_mb:.1f} -> final {final_rss_mb:.1f}); "
        f"budget 200 MB"
    )
    # Parent-side tracemalloc peak is tiny -- the parent never holds a
    # bar DataFrame or BacktestResult, only compact Trial records.
    assert peak_mb < 50, f"parent tracemalloc peak was {peak_mb:.1f} MB; budget 50 MB"


_BROKEN_STRATEGY = textwrap.dedent(
    '''
    """Strategy that raises during construction."""
    from tickforge.strategy.base import Strategy
    from tickforge.optimization.params import IntParam
    from tickforge.data.types import Timeframe


    class BrokenStrategy(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M5,)
        period = IntParam(default=1, low=1, high=10, step=1)

        @classmethod
        def from_params(cls, params):
            raise RuntimeError("intentional construction failure")

        def on_bar(self, ctx, bar) -> None:
            pass
    '''
).strip()


@pytest.mark.slow
async def test_pool_worker_error_does_not_crash_parent(tmp_path: Path) -> None:
    """A strategy that raises in `from_params` produces failed trials
    rather than a `BrokenProcessPool` exception. The error message is
    routed back into `optimizer_trials.error_message` so the user can
    see why."""
    plugin_dir = tmp_path / "strategies"
    plugin_dir.mkdir()
    (plugin_dir / "broken_strategy.py").write_text(_BROKEN_STRATEGY)

    bar_repo = _StubBarRepo()
    opt_repo = _StubOptRepo()
    strategy_cls = _load_strategy_from_plugin_dir(plugin_dir, "BrokenStrategy")
    runner = PoolOptimizerRunner(
        bar_repo=bar_repo,  # type: ignore[arg-type]
        optimizer_repo=opt_repo,  # type: ignore[arg-type]
        plugin_dir=plugin_dir,
    )
    spec = _spec_for(
        strategy_cls,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 2, tzinfo=UTC),
    )
    outcome = await runner.run(spec, GridSearchOptimizer(spec.search_space), n_workers=2)
    assert outcome.n_failed == 10
    assert outcome.n_completed == 0
    # Every failed trial carries the error message.
    failed_trials = [t for t in opt_repo.trials.values() if t.get("status") == "failed"]
    assert all(
        "intentional construction failure" in (t.get("error_message") or "") for t in failed_trials
    )
