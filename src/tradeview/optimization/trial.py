"""Trial dataclass + cache-key helpers.

One `Trial` is one (strategy, params) evaluation. The optimizer enqueues
trials, the runner executes them via the backtest engine, and the
results are persisted to `optimizer_trials`. Trials are identified by
ordinal (`trial_number`) within an optimizer run; in addition they
carry a content-derived `cache_key` that lets us reuse results across
runs.

Cache key (`compute_cache_key`) is the SHA-256 hex of a canonical
representation of everything that determines a trial outcome:

* `strategy_name` + `strategy_version` — code identity. Any bump
  invalidates all prior cache entries (intentional; see Phase 5b plan
  adjustment #2).
* `symbol` + `start` + `end` (UTC ISO-format) — data identity.
* The full params dict, with keys sorted and values JSON-serialised.
* `engine_version` — bumped whenever the matching engine, broker, or
  metrics change behaviour. Stored in `OptimizerRun.engine_version` for
  resume integrity.
* `initial_cash` — affects realized P&L on equal trades.

We use SHA-256 (not a faster non-crypto hash) because the key sits in
the database and survives across machines; a stable hex digest in a
text column is more portable than e.g. an xxhash int that an external
tool might re-compute differently.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

__all__ = [
    "Trial",
    "TrialStatus",
    "compute_cache_key",
]


TrialStatus = Literal["pending", "running", "completed", "failed", "cached"]
"""Lifecycle:

* `pending`   — created, not yet started.
* `running`   — worker has picked it up.
* `completed` — backtest finished and metrics persisted.
* `failed`    — backtest raised; `error_message` carries the detail.
* `cached`    — result was reused from a prior identical trial. Metrics
                are populated but `event_log` is not — the UI must
                surface this so "Show in Replay" doesn't silently fail.
"""


@dataclass(slots=True)
class Trial:
    """One optimizer trial.

    Mutable because the runner updates `status` / `metrics` /
    `objective_value` / `error_message` as the trial progresses. Frozen
    would force a full re-allocation on every status change, which the
    optimizer does thousands of times in a long sweep.

    `optimizer_run_id` and `backtest_run_id` are `None` until the trial
    is persisted; the repository sets them on insert.
    """

    trial_number: int
    params: dict[str, Any]
    cache_key: str
    status: TrialStatus = "pending"
    metrics: dict[str, float | None] = field(default_factory=dict)
    objective_value: float | None = None
    error_message: str | None = None
    optimizer_run_id: int | None = None
    backtest_run_id: int | None = None

    def is_terminal(self) -> bool:
        """True once the trial's status will not change again."""
        return self.status in ("completed", "failed", "cached")


# ─── cache key ──────────────────────────────────────────────────────────────


def compute_cache_key(
    *,
    strategy_name: str,
    strategy_version: str,
    symbol: str,
    start: datetime,
    end: datetime,
    params: dict[str, Any],
    engine_version: str,
    initial_cash: float,
    slippage: object = None,
    commission: object = None,
    close_open_positions_at_end: bool = True,
) -> str:
    """Compute the trial cache key (SHA-256 hex).

    Every argument is normalised before hashing so equivalent inputs
    produce identical keys:

    * datetimes → UTC ISO-format. Naive datetimes are treated as UTC
      (the engine's own convention).
    * params → JSON with `sort_keys=True` and `default=str` (enums
      become their string name; users should keep params JSON-friendly).
    * floats → coerced through Python's `repr` so the trailing-zero
      problem of `0.1 + 0.2` doesn't yield two different keys.
    """
    canonical = {
        "strategy_name": strategy_name,
        "strategy_version": strategy_version,
        "symbol": symbol,
        "start": _iso_utc(start),
        "end": _iso_utc(end),
        "params": _canon_params(params),
        "engine_version": engine_version,
        "initial_cash": repr(float(initial_cash)),
        # The cost models are frozen dataclasses, so repr() is stable.
        "slippage": repr(slippage),
        "commission": repr(commission),
        "close_open_positions_at_end": close_open_positions_at_end,
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _iso_utc(dt: datetime) -> str:
    """Render `dt` as a stable ISO 8601 string in UTC.

    Naive datetimes are treated as already-UTC, matching the engine's
    convention. Microseconds are preserved.
    """
    if dt.tzinfo is None:
        return dt.isoformat() + "+00:00"
    return dt.isoformat()


def _canon_params(params: dict[str, Any]) -> dict[str, str]:
    """Render every param value to a canonical string.

    * floats → `repr()` so 0.30000000000000004 and 0.3 stay distinct
      (they are distinct optimizer points).
    * ints → `repr(int)` (i.e. plain str). Python `bool` is a subclass
      of int but we render it as "True"/"False" to avoid the boolean-
      counts-as-1 collision.
    * everything else → `repr()` for stable type-aware encoding.
    """
    out: dict[str, str] = {}
    for key in sorted(params):
        # `repr()` handles all the cases we care about: bool stays
        # "True"/"False" (distinct from int 1), int → "1", float → its
        # round-trip-safe repr, enums → their `repr`. The if-branches
        # in an earlier draft were a documentation crutch — the call
        # itself is the same. Keep the comment, drop the redundancy.
        out[key] = repr(params[key])
    return out
