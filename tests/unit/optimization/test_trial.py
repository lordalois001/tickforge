"""Tests for `tradeview.optimization.trial`."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tradeview.optimization.trial import Trial, compute_cache_key

# ─── Trial dataclass ────────────────────────────────────────────────────────


def test_trial_defaults_to_pending() -> None:
    t = Trial(trial_number=0, params={"fast": 5}, cache_key="abc")
    assert t.status == "pending"
    assert t.metrics == {}
    assert t.objective_value is None
    assert not t.is_terminal()


@pytest.mark.parametrize("status", ["completed", "failed", "cached"])
def test_terminal_statuses_report_is_terminal(status: str) -> None:
    t = Trial(trial_number=0, params={}, cache_key="x", status=status)  # type: ignore[arg-type]
    assert t.is_terminal()


@pytest.mark.parametrize("status", ["pending", "running"])
def test_non_terminal_statuses(status: str) -> None:
    t = Trial(trial_number=0, params={}, cache_key="x", status=status)  # type: ignore[arg-type]
    assert not t.is_terminal()


# ─── cache key: stability ───────────────────────────────────────────────────


def _kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "strategy_name": "MyStrategy",
        "strategy_version": "0.1.0",
        "symbol": "NQ_100",
        "start": datetime(2024, 1, 1, tzinfo=UTC),
        "end": datetime(2024, 2, 1, tzinfo=UTC),
        "params": {"fast": 10, "slow": 30},
        "engine_version": "1.0",
        "initial_cash": 100_000.0,
    }
    base.update(overrides)
    return base


def test_cache_key_is_deterministic() -> None:
    a = compute_cache_key(**_kwargs())  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs())  # type: ignore[arg-type]
    assert a == b
    # SHA-256 hex is 64 chars.
    assert len(a) == 64
    int(a, 16)  # must be valid hex


def test_cache_key_is_order_independent_for_params() -> None:
    """Sorted-key normalisation means {a:1,b:2} hashes the same as
    {b:2,a:1} — the optimizer doesn't have to track insertion order."""
    a = compute_cache_key(**_kwargs(params={"fast": 10, "slow": 30}))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(params={"slow": 30, "fast": 10}))  # type: ignore[arg-type]
    assert a == b


# ─── cache key: sensitivity ─────────────────────────────────────────────────


def test_cache_key_changes_with_strategy_version() -> None:
    """Plan adjustment #2: a strategy version bump must invalidate cache."""
    a = compute_cache_key(**_kwargs(strategy_version="0.1.0"))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(strategy_version="0.2.0"))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_changes_with_engine_version() -> None:
    a = compute_cache_key(**_kwargs(engine_version="1.0"))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(engine_version="1.1"))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_changes_with_symbol() -> None:
    a = compute_cache_key(**_kwargs(symbol="NQ_100"))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(symbol="ES_500"))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_changes_with_time_window() -> None:
    a = compute_cache_key(**_kwargs(start=datetime(2024, 1, 1, tzinfo=UTC)))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(start=datetime(2024, 2, 1, tzinfo=UTC)))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_changes_with_initial_cash() -> None:
    a = compute_cache_key(**_kwargs(initial_cash=100_000.0))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(initial_cash=50_000.0))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_changes_with_each_param_value() -> None:
    a = compute_cache_key(**_kwargs(params={"fast": 10, "slow": 30}))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(params={"fast": 11, "slow": 30}))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_treats_naive_datetime_as_utc() -> None:
    """The engine's convention is UTC throughout, so a naive datetime
    must hash the same as the explicit-UTC version."""
    naive = datetime(2024, 1, 1)
    tz_utc = datetime(2024, 1, 1, tzinfo=UTC)
    a = compute_cache_key(**_kwargs(start=naive))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(start=tz_utc))  # type: ignore[arg-type]
    assert a == b


def test_cache_key_separates_bool_from_int_one() -> None:
    """Python `True == 1` but they aren't the same optimizer point —
    a boolean param flipping doesn't equal an int param going from 0→1."""
    a = compute_cache_key(**_kwargs(params={"flag": True}))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(params={"flag": 1}))  # type: ignore[arg-type]
    assert a != b


def test_cache_key_separates_floats_with_subtle_difference() -> None:
    a = compute_cache_key(**_kwargs(params={"x": 0.1 + 0.2}))  # type: ignore[arg-type]
    b = compute_cache_key(**_kwargs(params={"x": 0.3}))  # type: ignore[arg-type]
    # 0.1 + 0.2 != 0.3 in IEEE-754; we want the cache to reflect that
    # rather than collide them (the optimizer treats them as different
    # points and so should we).
    assert a != b
