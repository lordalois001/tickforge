"""Lightweight cProfile pass — designed to dump quickly so we can read the
hotpath shape inside the 15-min profile timebox.

Uses a 7-day synthetic bar stream, suppresses structlog so the strategy's
INFO calls don't dominate the cProfile output (the real cost we want to see
is the per-1s engine loop, not the per-trade logging that fires once per
day).
"""

from __future__ import annotations

import cProfile
import logging
import pstats
import sys
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

# Suppress structlog output so the profile reflects the engine hot path,
# not the per-trade INFO emission cost.
logging.basicConfig(level=logging.CRITICAL)
for name in ("strategy", "tradeview"):
    logging.getLogger(name).setLevel(logging.CRITICAL)

from scripts.bench_backtest import build_strategy, make_symbol_info, synth_bars  # noqa: E402

from tradeview.backtest.engine import BacktestEngine  # noqa: E402


def main() -> None:
    n_days = 7
    n = n_days * 24 * 3600
    print(f"Generating {n:,} synthetic 1s bars ({n_days} days)…", flush=True)
    t0 = time.perf_counter()
    bars = synth_bars(datetime(2025, 1, 1, tzinfo=UTC), n)
    print(f"  generated in {time.perf_counter() - t0:.2f}s; n_bars={len(bars):,}", flush=True)

    info = make_symbol_info()
    strategy = build_strategy()
    engine = BacktestEngine()

    # Warm-up (untimed, untraced).
    print("Warm-up untimed run…", flush=True)
    t0 = time.perf_counter()
    res = engine.run_with_bars(strategy=strategy, bars=bars, symbol_info=info)
    print(f"  warmup: {time.perf_counter() - t0:.2f}s — {len(res.trades)} trades", flush=True)

    # Wall-clock timed run.
    strategy2 = build_strategy()
    t0 = time.perf_counter()
    res = engine.run_with_bars(strategy=strategy2, bars=bars, symbol_info=info)
    wall_clock = time.perf_counter() - t0
    print(f"  timed:  {wall_clock:.2f}s — {len(res.trades)} trades", flush=True)

    # cProfile pass — fresh strategy, fresh broker.
    strategy3 = build_strategy()
    print("Running cProfile pass…", flush=True)
    tracemalloc.start()
    prof = cProfile.Profile()
    prof.enable()
    engine.run_with_bars(strategy=strategy3, bars=bars, symbol_info=info)
    prof.disable()
    snap = tracemalloc.take_snapshot()
    tracemalloc.stop()
    prof.dump_stats("/tmp/backtest_perf_pre.prof")
    print("  wrote /tmp/backtest_perf_pre.prof", flush=True)

    print("\n=== Top-15 cumulative ===", flush=True)
    pstats.Stats(prof).sort_stats("cumulative").print_stats(25)
    print("\n=== Top-15 tottime ===", flush=True)
    pstats.Stats(prof).sort_stats("tottime").print_stats(25)
    print("\n=== Top-15 memory allocators (by size) ===", flush=True)
    for stat in snap.statistics("lineno")[:15]:
        print(stat)
    print("\nEND_OF_PROFILE_OUTPUT", flush=True)


if __name__ == "__main__":
    main()
