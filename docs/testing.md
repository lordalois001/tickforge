# Testing

How to run the test suite locally and what each subset is for.

## The fast path (what runs by default)

```bash
uv run pytest
```

Runs everything **except** tests marked `slow`. The `addopts` in
`pyproject.toml` has `-m "not slow"` so the default sweep stays under
~20 s on a dev machine — fast enough to run on every save / on every
pre-commit hook without thinking about it.

This is what CI runs in the `Tests` job. A green run here is what
gates merging.

## Integration tests

Marked `pytest.mark.integration`. They run by default but
`tests/integration/conftest.py` auto-skips them when TimescaleDB
isn't reachable, so a clean dev box without Docker still gets a
green run — the integration tests just silently disappear.

To run them you need a TimescaleDB instance:

```bash
docker compose up -d db   # whatever your local setup is
uv run pytest tests/integration/
```

CI brings up `timescale/timescaledb:latest-pg16` as a service
container and migrates it to head before the test step, so these run
unconditionally in CI.

## Perf-regression tests (the slow ones)

Marked `pytest.mark.slow`. **Excluded from the default sweep**
because their throughput targets are calibrated for development
hardware and would be flaky / wrong on whatever runner you happen to
be on.

To run them explicitly:

```bash
uv run pytest -m slow -s
```

(The `-s` keeps the per-test print output visible — the perf tests
print measured throughput so a regression report can be assembled
from the log.)

CI runs them in a separate job (`Perf Regression (optional)`) with
`continue-on-error: true`. **A red perf job does not block PR
merges** — its purpose is to surface trends, not to gate. Treat the
job's output as an early-warning signal: if it goes from green to
red without a known cause, investigate.

### Expected ranges per hardware class

These are the numbers we see on different machines for
`tests/integration/test_p5_perf_regression.py`. Use them as a sanity
check, not a contract — runner load and thermal state shift the
numbers considerably.

| Hardware | Engine (SMA, bars/sec) | Replay 1x (ms/step) | Replay MAX (bars/sec) | Cache hit-rate |
|---|---:|---:|---:|---:|
| Apple Silicon (M-series, dev machine) | ~130 000 | 0.01 | ~2 750 | 99 % |
| x86-64 GitHub Actions runner | ~50 000 | ~0.05 | ~1 800 | 99 % |
| Older x86-64 laptop | ~40 000 | ~0.05 | ~1 500 | 99 % |

The targets baked into the test bodies (`TARGET_ENGINE_BARS_PER_SEC
= 100_000` etc.) are dev-machine numbers. A failing assertion on a
slower runner is **not** a regression — it's a hardware mismatch.
The right response to a CI perf failure is to look at the **trend**
across runs, not the absolute number.

## When to update perf targets

Two scenarios warrant editing the `TARGET_*` constants in
`tests/integration/test_p5_perf_regression.py`:

1. A real algorithmic improvement raises the dev-machine ceiling
   meaningfully (e.g. Numba JIT lands, engine throughput goes from
   130 k → 400 k bars/sec). Bump the target so the next regression
   is detectable.
2. A new strategy class genuinely needs lighter targets (e.g. the
   Phase-5b Optimizer adds heavy-feature strategies where 100 k is
   unrealistic). Parameterise the target by workload rather than
   relaxing the SMA target.

If you're tempted to lower a target *because CI is failing*, that's
the wrong path — use the optional perf job as a trend monitor
instead. CI hardware is not a benchmark machine.

## Running a specific subset

```bash
# Everything, including slow tests:
uv run pytest -m ""

# Only the Phase-5 validation sweep:
uv run pytest tests/integration/test_p5_*.py

# A single test with print output:
uv run pytest tests/integration/test_p5_perf_regression.py::test_engine_throughput_sma_crossover_on_90_days -v -s
```
