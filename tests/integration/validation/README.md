# Phase 2 End-to-End Validation

Scripts that drive the `BacktestEngine` against the **real Dukascopy NQ_100**
dataset on the user's machine, before the Phase 2 PR is merged. The output of
running these scripts is summarised in `docs/phase-2-validation.md`.

## One-time setup

```bash
docker compose up -d timescaledb
uv run alembic upgrade head
uv run tradeview symbols add NQ_100 \
    --asset-class future --tick-size 0.25 --tick-value 5 \
    --description "Nasdaq-100 Index (Dukascopy)"
uv run tradeview ingest dukascopy \
    --symbol NQ_100 \
    --path ~/Downloads/dukascopy_data/data/dukascopy/NQ_100/ \
    --since 2024-01-02 --until 2024-07-02
# Refresh CAGGs (each in its own session — refresh_continuous_aggregate
# cannot run in a transaction block).
docker exec tradeview-timescaledb psql -U tradeview -d tradeview \
    -c "CALL refresh_continuous_aggregate('bars_1m','2024-01-01'::timestamptz,'2024-07-15'::timestamptz);"
docker exec tradeview-timescaledb psql -U tradeview -d tradeview \
    -c "CALL refresh_continuous_aggregate('bars_5m','2024-01-01'::timestamptz,'2024-07-15'::timestamptz);"
docker exec tradeview-timescaledb psql -U tradeview -d tradeview \
    -c "CALL refresh_continuous_aggregate('bars_15m','2024-01-01'::timestamptz,'2024-07-15'::timestamptz);"
```

## Running

Each script is standalone and prints a JSON-line summary to stdout:

```bash
uv run python -m tests.integration.validation.a_deterministic
uv run python -m tests.integration.validation.b_sma_crossover
uv run python -m tests.integration.validation.c_bracket
uv run python -m tests.integration.validation.d_stress
uv run python -m tests.integration.validation.e_lookahead
```

These are **not** unit tests. They depend on the local dataset and database
being populated. They live here to be reproducible artefacts of the Phase 2
validation effort, not to be re-run in CI.
