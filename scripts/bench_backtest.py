"""Benchmark + profile the BacktestEngine on a 3-month-equivalent synthetic
NQ_100 1s-bar stream with the AsiaFakeout strategy.

Mirrors what `MainWindow._on_run_requested` assembles (strategy_cls(), S1 bars,
RunConfig, BacktestEngine().run_with_bars(...)) — without Qt and without DB.
Synthetic bars are used so the profile is reproducible on any machine; the
engine and BarBuilder/IndicatorCache hot paths are CPU-shape-equivalent
regardless of whether the closes are realistic NQ futures or sine waves.

Output:
* cProfile stats to ``/tmp/backtest_perf_pre.prof`` (or whatever path is
  passed via ``--out``).
* tracemalloc top-10 allocators to stdout.
* Wall-clock per run (median of N runs).

Usage:
    uv run python scripts/bench_backtest.py --months 3 --runs 3
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import random
import statistics

# Plugin discovery — the project keeps strategies under ``strategies/``
# (auto-loaded by tradeview at GUI startup). For a standalone benchmark we
# must import the module directly so AsiaFakeout registers as a Strategy
# subclass.
import sys
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from strategies.asia_fakeout import AsiaFakeout  # noqa: E402

from tradeview.backtest.engine import BacktestEngine  # noqa: E402
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe  # noqa: E402


def make_symbol_info() -> SymbolInfo:
    return SymbolInfo(
        symbol="NQ_100",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=5.0,
        description="E-mini Nasdaq-100 (synthetic for benchmark)",
        currency="USD",
    )


def synth_bars(start: datetime, n_seconds: int) -> list[Bar]:
    """Build n_seconds 1s bars with a deterministic small random walk that
    visits both Asia and London sessions so AsiaFakeout's intra-day branches
    actually execute. Pure stdlib so no extra deps; OHLC has real width so
    indicator updates aren't no-ops.
    """
    rng = random.Random(42)
    base = 20_000.0
    bars: list[Bar] = []
    t = start
    price = base
    for _i in range(n_seconds):
        # Drift + jitter; tuned so an average 6h Asia session breathes
        # ~20-80 points, giving the strategy real fakeout setups to chase.
        step = rng.gauss(0.0, 0.8)
        new_price = price + step
        # Tick-rounded OHLC within the 1s.
        o = price
        c = new_price
        hi = max(o, c) + abs(rng.gauss(0.0, 0.3))
        lo = min(o, c) - abs(rng.gauss(0.0, 0.3))
        bars.append(
            Bar(
                time=t,
                symbol="NQ_100",
                timeframe=Timeframe.S1,
                open=o,
                high=hi,
                low=lo,
                close=c,
                volume=rng.uniform(1.0, 10.0),
                tick_count=rng.randint(1, 30),
                buy_volume=None,
                sell_volume=None,
                vwap=(o + c) / 2,
            )
        )
        price = new_price
        t += timedelta(seconds=1)
    return bars


def build_strategy() -> AsiaFakeout:
    s = AsiaFakeout()
    # Loose params per Stream-2 brief.
    s.min_asia_box_pips = 5.0  # type: ignore[assignment]
    s.max_asia_box_pips = 200.0  # type: ignore[assignment]
    s.min_fakeout_pips = 2.0  # type: ignore[assignment]
    s.max_fakeout_pips = 100.0  # type: ignore[assignment]
    return s


def run_once(bars: list[Bar]) -> tuple[float, int, float]:
    info = make_symbol_info()
    strategy = build_strategy()
    engine = BacktestEngine()
    t0 = time.perf_counter()
    result = engine.run_with_bars(
        strategy=strategy,
        bars=bars,
        symbol_info=info,
        initial_cash=100_000.0,
    )
    dt = time.perf_counter() - t0
    return dt, len(result.trades), result.final_cash


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=3)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", type=str, default="/tmp/backtest_perf_pre.prof")
    ap.add_argument("--no-profile", action="store_true")
    args = ap.parse_args()

    # 3 months ≈ 90 days, but the strategy's daily session window means we
    # only care about ~16h/day of "interesting" iterations. Engine iterates
    # over ALL 1s bars regardless, so we just feed the equivalent of
    # `months * 30 * 24 * 3600` 1s bars.
    seconds_per_month = 30 * 24 * 3600
    n = args.months * seconds_per_month
    start = datetime(2025, 1, 1, tzinfo=UTC)
    print(f"Generating {n:,} synthetic 1s bars ({args.months} months)…", flush=True)
    t0 = time.perf_counter()
    bars = synth_bars(start, n)
    print(f"  generated in {time.perf_counter() - t0:.2f}s; n_bars={len(bars):,}", flush=True)

    # Warm-up run (JIT/import effects); discarded.
    print("Warm-up run…", flush=True)
    dt, n_trades, final_cash = run_once(bars)
    print(f"  warmup: {dt:.2f}s — {n_trades} trades, final_cash={final_cash:,.2f}", flush=True)

    # Timed runs.
    times: list[float] = []
    last_n_trades = None
    last_final_cash = None
    for i in range(args.runs):
        dt, n_trades, final_cash = run_once(bars)
        times.append(dt)
        last_n_trades = n_trades
        last_final_cash = final_cash
        print(
            f"  run {i + 1}/{args.runs}: {dt:.2f}s — {n_trades} trades, final={final_cash:,.2f}",
            flush=True,
        )

    median = statistics.median(times)
    print(f"\nMedian wall-clock: {median:.2f}s  (min={min(times):.2f}, max={max(times):.2f})")
    print(f"Trades: {last_n_trades}  final_cash: {last_final_cash}")

    if args.no_profile:
        return

    # cProfile pass — separate from the timed runs to keep the wall-clock
    # numbers untainted.
    print(f"\nRunning cProfile pass → {args.out}…", flush=True)
    tracemalloc.start()
    prof = cProfile.Profile()
    prof.enable()
    run_once(bars)
    prof.disable()
    snap = tracemalloc.take_snapshot()
    tracemalloc.stop()
    prof.dump_stats(args.out)
    print(f"  wrote {args.out}")

    # Top-10 cumulative + tottime.
    print("\n=== Top-10 cumulative ===")
    pstats.Stats(prof).sort_stats("cumulative").print_stats(20)
    print("\n=== Top-10 tottime ===")
    pstats.Stats(prof).sort_stats("tottime").print_stats(20)

    # tracemalloc.
    print("\n=== Top-10 memory allocators (by size) ===")
    for stat in snap.statistics("lineno")[:10]:
        print(stat)


if __name__ == "__main__":
    main()
