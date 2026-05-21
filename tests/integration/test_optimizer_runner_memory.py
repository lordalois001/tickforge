"""Tracemalloc + RSS baseline for the sequential `OptimizerRunner`.

We need to prove that a 100-trial sweep does not leak BEFORE adding a
process pool. The crash that motivated this whole branch was a
runaway list-comprehension; a real memory leak in the engine itself
would compound a thousand times worse under a pool, so the rule is:
"no pool until the sequential loop's tracemalloc trace is flat."

The test is intentionally NOT marked `integration` -- it uses only
in-memory stubs, no DB. It IS marked `slow` because 100 trials on
real bars takes ~10-30 seconds and we don't want it in the default
gating sweep. CI runs slow tests on the optional perf-regression job.

## Why these thresholds

* **RSS growth ceiling 100 MB**: a single trial allocates ~5 MB of
  short-lived data (broker, equity DataFrame, event log). With proper
  GC after each trial, steady-state RSS should oscillate within a
  20-30 MB envelope. We give a generous 100 MB cap so a slow-leaking
  reference (which is the bug class we'd want to catch) shows up
  long before this saturates, while still tolerating natural
  Python-allocator fragmentation.
* **Tracemalloc peak ceiling at trial 100 vs trial 10**: tracemalloc
  reports total Python-side allocation bytes; the peak should be
  bounded by the working set of one trial. We check that
  ``peak_at_100 / peak_at_10`` is below 3x -- if a trial leaks 1 KB
  per run the ratio is closer to 11x, and a 1 MB leak is closer to
  1000x.

If the test ever flaps on CI, the right response is to investigate
the leak -- NOT to relax the threshold. Hardware noise affects RSS,
but tracemalloc is deterministic for a fixed seed.
"""

from __future__ import annotations

import gc
import tracemalloc
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl
import psutil
import pytest

from tradeview.data.storage.optimizer_repository import OptimizerRunRecord
from tradeview.data.types import BAR_SCHEMA, AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.optimization.objective import MetricObjective
from tradeview.optimization.optimizer import GridSearchOptimizer
from tradeview.optimization.params import IntParam
from tradeview.optimization.runner import OptimizerRunner, RunSpec
from tradeview.optimization.search_space import IntRange, SearchSpace
from tradeview.optimization.trial import Trial
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

# ─── stubs ──────────────────────────────────────────────────────────────────


class _NoTrade(Strategy):
    """Never trades. Memory pressure must come from the engine machinery
    (broker, equity log, indicator cache), NOT the strategy itself, so
    we can attribute any growth to the runner's housekeeping."""

    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    period = IntParam(default=1, low=1, high=200, step=1)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _make_bars(n: int = 600) -> list[Bar]:
    """600 S1 bars = 10 minutes of synthetic data. Two M5 bars close
    inside that window -- enough to exercise the on_bar callback at
    least once per trial."""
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
    """Minimal in-memory repo. Crucially does NOT retain BacktestResult
    objects -- only metric dicts -- which is exactly the discipline the
    real repository enforces via its JSONB schema."""

    def __init__(self) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.trials: dict[int, dict[str, Any]] = {}
        self.cache: dict[str, dict[str, Any]] = {}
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
        return None  # not exercised in memory baseline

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

    async def find_cached_trial(self, cache_key: str) -> dict[str, Any] | None:
        return None

    async def insert_backtest_run(self, **kwargs: Any) -> int:
        bid = self._next_bt
        self._next_bt += 1
        return bid

    async def list_trials(self, run_id: int) -> list[Trial]:
        return []


# ─── test ───────────────────────────────────────────────────────────────────


_N_TRIALS = 100
_RSS_GROWTH_CEILING_MB = 100.0
_TRACEMALLOC_PEAK_GROWTH_RATIO = 3.0


@pytest.mark.slow
async def test_runner_100_trials_does_not_leak() -> None:
    """Sequential 100-trial baseline. Drives an `IntRange(1, 100)` grid
    over `_NoTrade`. Records RSS + tracemalloc peak every 10 trials and
    asserts both budgets hold."""
    bar_repo = _StubBarRepo()
    opt_repo = _StubOptRepo()
    runner = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)  # type: ignore[arg-type]

    space = SearchSpace.from_strategy(
        _NoTrade, overrides={"period": IntRange(1, _N_TRIALS, step=1)}
    )
    spec = RunSpec(
        strategy_cls=_NoTrade,
        symbol="NQ_100",
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        search_space=space,
        objective=MetricObjective("final_cash", name="final_cash"),
        initial_cash=100_000.0,
    )

    process = psutil.Process()
    # Warm up: one full GC pass and a baseline RSS reading after the
    # imports + bar materialisation, so we measure the runner's
    # incremental footprint and not python's startup overhead.
    gc.collect()
    baseline_rss_mb = process.memory_info().rss / 1024 / 1024

    tracemalloc.start()
    snapshots: list[tuple[int, float, float]] = []  # (trial_number, rss_mb, peak_mb)

    def _record(trial: Trial) -> None:
        if trial.trial_number % 10 != 9:
            return
        rss_mb = process.memory_info().rss / 1024 / 1024
        _current, peak = tracemalloc.get_traced_memory()
        snapshots.append((trial.trial_number, rss_mb, peak / 1024 / 1024))

    optimizer = GridSearchOptimizer(space)
    outcome = await runner.run(spec, optimizer, on_trial=_record)

    tracemalloc.stop()

    # Surface the numbers in pytest -s output so a perf-regression
    # job can record per-hardware trend lines without ad-hoc parsing.
    print(
        f"\n[memory-baseline] baseline_rss={baseline_rss_mb:.1f}MB "
        f"final_rss={snapshots[-1][1]:.1f}MB "
        f"rss_growth={snapshots[-1][1] - baseline_rss_mb:.1f}MB "
        f"peak_first={snapshots[0][2]:.2f}MB "
        f"peak_last={snapshots[-1][2]:.2f}MB "
        f"peak_ratio={snapshots[-1][2] / snapshots[0][2]:.2f}x"
    )

    # Sanity: the run actually executed all the trials we asked for.
    assert outcome.n_completed == _N_TRIALS, (
        f"expected {_N_TRIALS} completed trials, got {outcome.n_completed} "
        f"(failed={outcome.n_failed}, cached={outcome.n_cached})"
    )
    assert len(snapshots) >= _N_TRIALS // 10, (
        f"expected at least {_N_TRIALS // 10} snapshots, got {len(snapshots)}"
    )

    # RSS growth check: final - baseline.
    final_rss_mb = snapshots[-1][1]
    rss_growth_mb = final_rss_mb - baseline_rss_mb
    assert rss_growth_mb < _RSS_GROWTH_CEILING_MB, (
        f"RSS grew by {rss_growth_mb:.1f} MB across {_N_TRIALS} trials "
        f"(baseline {baseline_rss_mb:.1f} → final {final_rss_mb:.1f}); "
        f"ceiling is {_RSS_GROWTH_CEILING_MB:.0f} MB. Snapshots: {snapshots}"
    )

    # Tracemalloc peak ratio: 1st snapshot vs last snapshot.
    peak_first = snapshots[0][2]
    peak_last = snapshots[-1][2]
    ratio = peak_last / peak_first if peak_first > 0 else float("inf")
    assert ratio < _TRACEMALLOC_PEAK_GROWTH_RATIO, (
        f"tracemalloc peak grew {ratio:.2f}x across {_N_TRIALS} trials "
        f"(first snapshot peak {peak_first:.1f} MB → last {peak_last:.1f} MB); "
        f"budget is {_TRACEMALLOC_PEAK_GROWTH_RATIO}x. Snapshots: {snapshots}"
    )
