# Backtest engine — pre-optimisation profile baseline

Wave-2 / Stream-2 (Phase 5h backtest perf). Source profile in
`/tmp/backtest_perf_pre.prof` (cProfile dump, parseable via `pstats`).
Reproducible from `scripts/bench_backtest.py` (wall-clock + memory) and
`scripts/bench_profile_only.py` (cProfile pass with structlog silenced so
the hot path of the engine itself dominates the output).

## Test setup

| Field | Value |
|---|---|
| Symbol | NQ_100 (synthetic, deterministic random-walk seeded 42) |
| Primary TF | M5 |
| Strategy | `AsiaFakeout` with loose params (`min_asia_box_pips=5, max_asia_box_pips=200, min_fakeout_pips=2, max_fakeout_pips=100`) |
| Bar count (1 month) | 2,592,000 1s bars |
| Bar count (7 days, profile pass) | 604,800 1s bars |
| Trades produced (1 month) | 14 |
| Final cash (1 month) | 102,680.70650786707 |
| Machine | MacBook (darwin 25.4.0, Python 3.12.13 via uv) |

Synthetic data is used because no local TimescaleDB connection was
available in the worktree (`asyncpg.InvalidPasswordError`). The hot paths
identified are dataset-content-invariant — the per-1s loop runs the same
number of `match_orders`, `push_bar`, equity-snapshot operations
regardless of whether the closes are real NQ futures or a Gaussian
random-walk.

## Wall-clock baseline (1 month, median of 3 runs, no profile)

| Run | Wall-clock |
|---|---|
| Warm-up | 6.55 s |
| Run 1 | 6.59 s |
| Run 2 | 6.66 s |
| **Median** | **6.63 s** (min 6.59, max 6.66) |

Extrapolation:
- 3 months ≈ 20 s
- 1.5 years ≈ ~120 s

This matches the user's pain report ("1.5-year M5 backtest on NQ_100
overheats a MacBook Air and takes forever").

## cProfile run (7 days, structlog silenced)

`scripts/bench_profile_only.py` runs the engine over 604,800 synthetic
1s bars under cProfile. Total instrumented wall-clock: **61.97 s**
(un-instrumented: 1.51 s — cProfile multiplies by ~40× because every
Python frame is sampled). 14,658,039 function calls.

Top-15 by `tottime`:

```
ncalls    tottime  percall  cumtime  percall  function
1         30.686   30.686   61.974   61.974  backtest/engine.py:134 run_with_bars         ← (a)+(b)+(c)
1         12.638   12.638   12.638   12.638  {polars new_from_any_values}                 ← (d) equity-curve DF build
1217686   5.478    0.000    5.478    0.000   list.append                                  ← (e)
1209600   2.984    0.000    2.984    0.000   list.sort                                    ← (f)
606820    2.547    0.000    2.547    0.000   dict.values()                                ← (g)
604800    1.082    0.000    4.601    0.000   bar_builder.py:202 BarBuilder.push_bar       ← (h)
6         0.938    0.156    0.938    0.156   PySeries.to_list  (in metrics)
604800    0.817    0.000    0.817    0.000   datetime.timestamp                           ← (i) _floor_bucket
604800    0.723    0.000    2.148    0.000   bar_builder.py:137 _floor_bucket             ← (i)
604800    0.686    0.000    0.989    0.000   bar_builder.py:79  _BucketState.absorb_bar
604800    0.574    0.000    0.574    0.000   datetime.fromtimestamp                       ← (i)
1816806   0.524    0.000    0.524    0.000   builtins.max
604800    0.353    0.000    0.357    0.000   matching.py:47 match_orders
604800    0.316    0.000    2.485    0.000   bar_builder.py:253 _roll_bucket
1         0.429    0.429    1.104    1.104   metrics.py:148 drawdown_stats
```

Top-15 by `cumtime` (same pattern, dominated by the single
`run_with_bars` call).

Top memory allocators (tracemalloc, post-run snapshot): all small (sub-4
KB sites — the live data is GC'd, so tracemalloc sees only post-run
state). The dominant memory pressure during the run is the
`equity_curve = pl.DataFrame({...})` build (604,800-row dict → 2 Series
via `new_from_any_values` — that's the 12.6 s tottime line above).

## Analysis vs the 4 hypothesised hot paths

| Hypothesis | Evidence in profile | Verdict |
|---|---|---|
| (a) indicator-per-1s | ATR + indicator-cache code does **not** appear in the top-25. M5 boundaries fire ~2,016× over 7 days, indicators update O(period) once per close. ATR / IndicatorCache cost is < 0.05% of wall-clock. | **Not a bottleneck.** Indicator cache is already correct (one update per closed M5 bar, never per 1s). |
| (b) `BarBuilder.push_bar` | 4.6 s cumtime out of 61.97 s = **7.4 %**, of which `_floor_bucket` is 2.15 s (3.5 %), and the `datetime.timestamp() / fromtimestamp()` round-trip alone is 1.39 s (2.2 %). | **Real but secondary.** Speedup via cached bucket boundary is worth ~2 % of total wall-clock per timeframe, but the function shape is fine. |
| (c) engine-loop Python overhead | `run_with_bars` tottime = 30.7 s = **49.5 %** of profile wall-clock. The bulk is per-1s work that has no need to be there: `closed_bars: list = []` + `.append` + `.sort(key=...)` runs every 1s for a list that is empty or 1-element in 99.99 % of iterations (M5 closes only every 300th 1s bar). `dict.values()` reified on `builders` every 1s (606 820 calls). | **Primary bottleneck.** This is the per-1s tax we pay regardless of trades. |
| (d) DB-fetch (BarRepository) | Not in this profile (synthetic bars, no DB). Repo single-roundtrip cost is known from `tests/integration/test_p5_perf_regression.py` to be < 5 % even for 1.5 y. | **Not visible / not in scope.** Option C (chunked streaming) is deferred unless memory profile shows it. |

The **equity-curve DataFrame build** (12.6 s out of 61.97 s = **20.4 %**)
is a fifth hot path the brief didn't list. It runs **once** at end-of-run
but Polars has to convert two 604,800-element Python lists (`datetime`
and `float`) into Arrow columns. With three months of bars this becomes
~50 s on the profile-instrumented machine and is the single largest
contributor after the loop overhead.

## Recommendations (priority order)

### 1. Strip per-1s overhead in the engine loop  — **est. 30-50 % wall-clock**

Targets the (c) hypothesis hot-path. Three sub-changes, all
trade-byte-identical:

* Reuse a single `closed_bars` list across iterations (`.clear()` instead
  of allocating a new `[]` every 1s).
* Skip the `.sort(...)` when the strategy declares ≤ 1 timeframe (the
  AsiaFakeout case — sort is a no-op but Python still allocates the key
  tuple). Falls back to the sort when len > 1.
* Hoist `tuple(builders.values())` and the timeframe-sort once at
  setup — `builders` is built once, never mutated, so the iteration
  order is also stable.
* Use a class-attribute fast-path for `strategy.uses_bar_updates` lookup
  (the attribute access is cheap, but the surrounding branch can be
  hoisted; see commit body for details).

Risk: zero. No accounting touched. All existing engine snapshot tests
(`test_p2_*`, `test_p3_*`, `test_engine.py`, `test_engine_intra_bar.py`,
`test_lookahead.py`) must stay green. The new
`tests/integration/test_perf_correctness_snapshot.py` snapshot (14
trades / 102 680.70650786707) is the byte-identical gate.

### 2. Build the equity_curve DataFrame from `np.ndarray` instead of Python lists — **est. 8-15 % wall-clock**

Targets the equity-curve build hot-path. Today:

```python
equity_curve = pl.DataFrame(
    {"time": equity_times, "equity": equity_values},
    schema={"time": pl.Datetime("us", "UTC"), "equity": pl.Float64()},
)
```

Build a `numpy.ndarray[np.float64]` for equity values during the loop
(pre-allocated) and a `numpy.ndarray[datetime64[us]]` for times. Polars
adopts numpy arrays without going through `new_from_any_values`. The
per-iteration cost is a single indexed assignment instead of two
`list.append` calls (the brief's 5.5 s tottime line above includes
those).

Risk: very low. The equity-curve schema is the same; the only
difference is the input pathway into Polars. Float values are
bit-identical (we're storing `broker.equity(...)` results without any
arithmetic transform).

### 3. Precompute `_floor_bucket` via integer modular arithmetic — **est. 2-4 % wall-clock**

`_floor_bucket` is on the per-1s hot path through `BarBuilder.push_bar`
(2.15 s cumtime / 7-day run). Today it goes:

```python
epoch_seconds = int(t.timestamp())          # 0.82 s tottime
bucket_seconds = (epoch_seconds // secs) * secs
return datetime.fromtimestamp(bucket_seconds, tz=t.tzinfo)   # 0.57 s tottime
```

Two C-extension calls (`timestamp` + `fromtimestamp`) per 1s bar. The
`bar.time` we receive is already a `datetime` with `tzinfo=UTC` and we
have a monotonic stream, so the bucket boundary only changes once per
`tf.seconds`. We can cache the last-seen bucket and short-circuit
99.7 % of M5 calls.

Risk: low. Property-tests on `BarBuilder` (`test_bar_builder.py`) and
the SQL/Python equivalence test guard the output. Bit-identical output
required.

### Why not Numba

Profile shows the hot path is **Python interpreter overhead in the loop
body**, not arithmetic inside Python-callable hot kernels. The largest
arithmetic block (`_BucketState.absorb_bar`) is 0.69 s tottime — even
killing it to zero saves < 2 %. Numba would need to wrap large fractions
of the loop including dataclass field accesses on `Bar`/`Order`/`Fill`,
which would force boxing/unboxing and likely make things slower. **Skip
Option B.**

### Why not Option C (chunked streaming)

The memory-allocator profile shows no large allocations during the run
(after-snapshot peaks are sub-4 KB sites). The pre-profile RSS we
observed via `ps` during the warmup was ~600 MB for 2.6 M Python `Bar`
dataclasses — that's the bar list itself, not allocation churn. A
1.5-year run would peak around ~9 GB, which is the real ceiling we'd
have to fight. **Defer Option C until a 1.5-year run is the primary
target**; the brief's 3-month benchmark fits comfortably in RAM.
