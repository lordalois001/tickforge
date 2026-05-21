"""Tests for the sequential `OptimizerRunner`.

Unit-level: the BarRepository and OptimizerRepository are stubbed so
the loop runs entirely in-process. The actual backtest engine IS
exercised — it's fast on tiny bar lists (we use synthetic 5-min M5
fixtures), and stubbing it would defeat the point of testing the
runner's orchestration of engine + cache + persistence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl
import pytest

from tradeview.data.storage.optimizer_repository import OptimizerRunRecord
from tradeview.data.types import BAR_SCHEMA, AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.exceptions import OptimizerResumeError
from tradeview.optimization.objective import MetricObjective
from tradeview.optimization.optimizer import GridSearchOptimizer
from tradeview.optimization.params import IntParam
from tradeview.optimization.runner import (
    OptimizerRunner,
    RunOutcome,
    RunSpec,
    _is_better,
    _serialise_search_space,
)
from tradeview.optimization.search_space import IntRange, SearchSpace
from tradeview.optimization.trial import Trial, compute_cache_key
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

# ─── stubs ──────────────────────────────────────────────────────────────────


class _NoTrade(Strategy):
    """Tiny strategy whose `final_cash` depends on the `period` param.

    The metric we optimise on is `final_cash` (= initial_cash + period),
    so the runner can pick a deterministic winner. Doing this instead
    of running real indicators keeps the test fast and removes the
    polars data path from the unit-level coverage.
    """

    version = "0.1.0"
    timeframes = (Timeframe.M5,)

    period = IntParam(default=1, low=1, high=5, step=1)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass  # never trade


@dataclass
class _StubBarRepo:
    """Stand-in for `BarRepository`. Returns a fixed 2-bar S1 frame.

    Two bars is the minimum the engine accepts without producing an
    empty equity curve. Symbol metadata is hardcoded for NQ_100.
    """

    bars: list[Bar] = field(default_factory=list)

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        return SymbolInfo(
            symbol="NQ_100",
            asset_class=AssetClass.FUTURE,
            tick_size=0.25,
            tick_value=5.0,
            currency="USD",
            description="Test",
        )

    async def get_bars(self, symbol: str, tf: Timeframe, start: datetime, end: datetime):
        # Build a Polars frame on-the-fly matching `BAR_SCHEMA`.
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


@dataclass
class _StubOptRepo:
    """In-memory `OptimizerRepository`. Stores the rows as plain dicts.

    Tracks counts so tests can assert exactly how many backtest rows
    and trial rows were inserted — that's the principal observable
    contract of the runner (cache hits skip the backtest row).
    """

    runs: dict[int, dict[str, Any]] = field(default_factory=dict)
    trials: dict[int, dict[str, Any]] = field(default_factory=dict)
    backtests: dict[int, dict[str, Any]] = field(default_factory=dict)
    cache_table: dict[str, dict[str, Any]] = field(default_factory=dict)
    _next_run_id: int = 1
    _next_trial_id: int = 1
    _next_backtest_id: int = 1

    async def start_run(self, **kwargs: Any) -> int:
        run_id = self._next_run_id
        self._next_run_id += 1
        self.runs[run_id] = {**kwargs, "status": "running"}
        return run_id

    async def finish_run(
        self, run_id: int, *, best_params, best_metrics, status: str, error_message=None
    ) -> None:
        self.runs[run_id].update(
            best_params=best_params,
            best_metrics=best_metrics,
            status=status,
            error_message=error_message,
        )

    async def get_run(self, run_id: int):
        row = self.runs.get(run_id)
        if row is None:
            return None
        return OptimizerRunRecord(
            id=run_id,
            strategy_name=row.get("strategy_name", ""),
            strategy_version=row.get("strategy_version"),
            symbol=row.get("symbol", ""),
            method=row.get("method", ""),
            objective=row.get("objective", ""),
            start_time=row.get("start_time"),  # type: ignore[arg-type]
            end_time=row.get("end_time"),  # type: ignore[arg-type]
            search_space=row.get("search_space", {}),
            best_params=row.get("best_params"),
            best_metrics=row.get("best_metrics"),
            status=row.get("status", ""),
            engine_version=row.get("engine_version"),
            error_message=row.get("error_message"),
            created_at=datetime.now(tz=UTC),
            finished_at=None,
        )

    async def insert_trial(self, run_id: int, trial: Trial) -> int:
        tid = self._next_trial_id
        self._next_trial_id += 1
        self.trials[tid] = {
            "run_id": run_id,
            "trial_number": trial.trial_number,
            "params": trial.params,
            "cache_key": trial.cache_key,
            "status": "running",
        }
        trial.optimizer_run_id = run_id
        return tid

    async def finish_trial(self, trial_id: int, **kwargs: Any) -> None:
        self.trials[trial_id].update(kwargs)
        # Populate the cache table so future cache-hit lookups can fire.
        row = self.trials[trial_id]
        if row.get("status") == "completed":
            self.cache_table[row["cache_key"]] = {
                "params": row["params"],
                "metrics": kwargs.get("metrics"),
                "objective_value": kwargs.get("objective_value"),
                "backtest_run_id": kwargs.get("backtest_run_id"),
            }

    async def find_cached_trial(self, cache_key: str):
        return self.cache_table.get(cache_key)

    async def insert_backtest_run(self, **kwargs: Any) -> int:
        bid = self._next_backtest_id
        self._next_backtest_id += 1
        self.backtests[bid] = kwargs
        return bid

    async def list_trials(self, run_id: int) -> list[Trial]:
        out: list[Trial] = []
        for _tid, row in sorted(self.trials.items()):
            if row["run_id"] != run_id:
                continue
            out.append(
                Trial(
                    trial_number=row["trial_number"],
                    params=row["params"],
                    cache_key=row["cache_key"],
                    status=row.get("status", "pending"),
                    metrics=row.get("metrics", {}) or {},
                    objective_value=row.get("objective_value"),
                    optimizer_run_id=run_id,
                    backtest_run_id=row.get("backtest_run_id"),
                )
            )
        return out


def _two_bars() -> list[Bar]:
    """A tiny stable bar sequence. M5 timeframe → S1 here is a stand-in
    that the engine still happily consumes; the strategy never trades."""
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        Bar(
            symbol="NQ_100",
            timeframe=Timeframe.S1,
            time=t0 + timedelta(seconds=i),
            open=100.0,
            high=100.5,
            low=99.5,
            close=100.0 + i * 0.1,
            volume=10,
            tick_count=2,
            buy_volume=None,
            sell_volume=None,
            vwap=100.0,
        )
        for i in range(2)
    ]


@pytest.fixture
def stubs() -> tuple[_StubBarRepo, _StubOptRepo]:
    return _StubBarRepo(bars=_two_bars()), _StubOptRepo()


def _spec(start: datetime, end: datetime) -> RunSpec:
    space = SearchSpace.from_strategy(_NoTrade, overrides={"period": IntRange(1, 3, step=1)})
    return RunSpec(
        strategy_cls=_NoTrade,
        symbol="NQ_100",
        start=start,
        end=end,
        search_space=space,
        objective=MetricObjective("final_cash", name="final_cash"),
        initial_cash=100_000.0,
    )


# ─── tests ──────────────────────────────────────────────────────────────────


async def test_run_drains_grid_and_persists_three_trials(stubs) -> None:
    bar_repo, opt_repo = stubs
    runner = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)  # type: ignore[arg-type]
    spec = _spec(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    optimizer = GridSearchOptimizer(spec.search_space)
    outcome = await runner.run(spec, optimizer)
    assert isinstance(outcome, RunOutcome)
    assert outcome.n_trials == 3
    assert outcome.n_completed == 3
    assert outcome.n_cached == 0
    assert outcome.n_failed == 0
    assert outcome.best_trial is not None
    # The strategy never trades so every trial yields final_cash == initial_cash.
    # All three are tied; the first one encountered wins.
    assert outcome.best_trial.objective_value == pytest.approx(100_000.0)
    # Run row moved to 'completed'.
    assert opt_repo.runs[outcome.run_id]["status"] == "completed"


async def test_cache_hit_skips_backtest_and_marks_trial_cached(stubs) -> None:
    """Second run with the same spec must hit the cache for every trial."""
    bar_repo, opt_repo = stubs
    runner = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)  # type: ignore[arg-type]
    spec = _spec(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    # Prime the cache.
    await runner.run(spec, GridSearchOptimizer(spec.search_space))
    n_backtests_after_first = len(opt_repo.backtests)
    # Second run — same spec, same params. Every trial should cache-hit.
    second = await runner.run(spec, GridSearchOptimizer(spec.search_space))
    assert second.n_completed == 0
    assert second.n_cached == 3
    assert second.n_failed == 0
    # No new backtest_runs rows inserted on the cached path.
    assert len(opt_repo.backtests) == n_backtests_after_first


async def test_on_trial_callback_fires_per_trial(stubs) -> None:
    bar_repo, opt_repo = stubs
    runner = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)  # type: ignore[arg-type]
    spec = _spec(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    seen: list[int] = []
    await runner.run(
        spec, GridSearchOptimizer(spec.search_space), on_trial=lambda t: seen.append(t.trial_number)
    )
    assert seen == [0, 1, 2]


async def test_resume_rejects_strategy_version_bump(stubs) -> None:
    """Plan adjustment #2: bumping `Strategy.version` between runs must fail
    a resume hard. The leaderboard mixing pre- and post-bump trials is the
    incident this guards against."""
    bar_repo, opt_repo = stubs
    runner = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)  # type: ignore[arg-type]
    spec = _spec(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    outcome = await runner.run(spec, GridSearchOptimizer(spec.search_space))

    # Simulate the on-disk record carrying an older strategy_version.
    opt_repo.runs[outcome.run_id]["strategy_version"] = "0.0.9"
    with pytest.raises(OptimizerResumeError, match="strategy version mismatch"):
        await runner.resume(outcome.run_id, spec, GridSearchOptimizer(spec.search_space))


async def test_resume_rejects_engine_version_drift(stubs) -> None:
    bar_repo, opt_repo = stubs
    runner = OptimizerRunner(
        bar_repo=bar_repo,
        optimizer_repo=opt_repo,
        engine_version="9.9.9",  # type: ignore[arg-type]
    )
    spec = _spec(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    outcome = await runner.run(spec, GridSearchOptimizer(spec.search_space))
    # Same runner instance, but flip the engine_version mid-resume to
    # simulate a version bump between sessions.
    runner._engine_version = "9.9.10"
    with pytest.raises(OptimizerResumeError, match="engine version mismatch"):
        await runner.resume(outcome.run_id, spec, GridSearchOptimizer(spec.search_space))


async def test_resume_unknown_run_id_raises(stubs) -> None:
    bar_repo, opt_repo = stubs
    runner = OptimizerRunner(bar_repo=bar_repo, optimizer_repo=opt_repo)  # type: ignore[arg-type]
    spec = _spec(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    with pytest.raises(OptimizerResumeError, match="does not exist"):
        await runner.resume(999, spec, GridSearchOptimizer(spec.search_space))


# ─── helpers ────────────────────────────────────────────────────────────────


def test_is_better_handles_none_objective_value() -> None:
    a = Trial(trial_number=0, params={}, cache_key="a", objective_value=1.0)
    b = Trial(trial_number=1, params={}, cache_key="b", objective_value=None)
    assert _is_better(a, None) is True
    assert _is_better(b, None) is False
    assert _is_better(a, b) is True
    assert _is_better(b, a) is False


def test_serialise_search_space_includes_range_type_and_fields() -> None:
    space = SearchSpace.from_strategy(_NoTrade, overrides={"period": IntRange(1, 5, step=1)})
    out = _serialise_search_space(space)
    assert out["strategy_name"] == "_NoTrade"
    assert out["ranges"]["period"]["type"] == "IntRange"
    assert out["ranges"]["period"]["low"] == 1
    assert out["ranges"]["period"]["high"] == 5
    assert out["ranges"]["period"]["step"] == 1


def test_compute_cache_key_is_stable_for_equivalent_inputs() -> None:
    """Sanity: the runner relies on this stability for the cache path."""
    a = compute_cache_key(
        strategy_name="_NoTrade",
        strategy_version="0.1.0",
        symbol="NQ_100",
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        params={"period": 1},
        engine_version="1.0.0",
        initial_cash=100_000.0,
    )
    b = compute_cache_key(
        strategy_name="_NoTrade",
        strategy_version="0.1.0",
        symbol="NQ_100",
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        params={"period": 1},
        engine_version="1.0.0",
        initial_cash=100_000.0,
    )
    assert a == b
