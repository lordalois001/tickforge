"""Snapshot guard for the Wave-2 / Stream-2 perf-optimisation work.

The Stream-2 brief mandates: for the SAME inputs, ``len(trades)`` and
``final_cash`` MUST be byte-identical before and after the optimisations.
This snapshot is the gate.

The inputs are deterministic synthetic 1s bars produced by
``scripts.bench_backtest.synth_bars`` (seed=42 inside that module). The
strategy is :class:`AsiaFakeout` with loose params per the brief. The
expected values were captured from the pre-optimisation baseline run
recorded in ``docs/perf-profile-backtest-pre.md``.

Re-running this against ``main`` (= pre-opt) and the optimisation branches
must produce identical ``(n_trades, final_cash)`` — any drift fails the
test and rejects the change.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

# Import lazily-after-path-fixup because the strategy lives in `strategies/`
# (plugin folder), not under `src/tradeview/strategies/`.
from scripts.bench_backtest import build_strategy, make_symbol_info, synth_bars  # noqa: E402

from tradeview.backtest.engine import BacktestEngine  # noqa: E402

# Captured from the pre-optimisation run (1 month = 30 days of synthetic 1s
# bars seeded at 2025-01-01). See `docs/perf-profile-backtest-pre.md` for the
# wall-clock baseline that produced these.
EXPECTED_N_TRADES_1MO = 14
EXPECTED_FINAL_CASH_1MO = 102_680.70650786707


@pytest.mark.integration
def test_backtest_snapshot_byte_identical_1mo() -> None:
    """1-month synthetic backtest must match the pre-opt snapshot exactly.

    Byte-identical ``final_cash`` is the discipline: float-precision drift
    from any optimisation (e.g. summation reordering in a numba kernel)
    would burn here and block the merge.
    """
    seconds_per_month = 30 * 24 * 3600
    bars = synth_bars(datetime(2025, 1, 1, tzinfo=UTC), seconds_per_month)
    strategy = build_strategy()
    info = make_symbol_info()
    engine = BacktestEngine()

    result = engine.run_with_bars(
        strategy=strategy,
        bars=bars,
        symbol_info=info,
        initial_cash=100_000.0,
    )

    assert len(result.trades) == EXPECTED_N_TRADES_1MO, (
        f"trade count changed: {len(result.trades)} != {EXPECTED_N_TRADES_1MO}"
    )
    assert result.final_cash == EXPECTED_FINAL_CASH_1MO, (
        f"final_cash drifted: {result.final_cash!r} != {EXPECTED_FINAL_CASH_1MO!r}"
    )
