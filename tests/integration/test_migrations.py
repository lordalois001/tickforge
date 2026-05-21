"""End-to-end test of the Alembic migration chain against TimescaleDB.

Covers Phase 1a Migration 0001 through 0005:

* Tables exist with the expected columns and constraints
* `bars_1s` is registered as a hypertable
* Continuous aggregates exist for 1m, 5m, 15m
* CAGGs aggregate volume fields correctly (sum + VWAP weighted)
* Compression policy is applied to `bars_1s`
* FK ON DELETE CASCADE works for symbol_mappings
* JSONB columns accept and return structured data
* CHECK constraints reject invalid OHLC

Marked `integration` and skipped automatically when no DB is reachable
(see `tests/integration/conftest.py`).
"""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import dict_row
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.integration


@pytest.fixture
def clean_data(db_engine: Engine, raw_conn: psycopg.Connection) -> Generator[None, None, None]:
    """Truncate user tables between tests so they don't pollute each other.

    The migration chain is run once per session; data is wiped per test.
    """
    with raw_conn.cursor() as cur:
        cur.execute(
            "TRUNCATE TABLE optimizer_trials, optimizer_runs, backtest_runs, "
            "symbol_mappings, bars_1s, symbols RESTART IDENTITY CASCADE"
        )
    yield


def _insert_symbol(conn: psycopg.Connection, ticker: str = "ES") -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol, asset_class, tick_size, tick_value) "
            "VALUES (%s, 'future', 0.25, 12.50) RETURNING id",
            (ticker,),
        )
        row = cur.fetchone()
        assert row is not None
        return int(row[0])


# ─── Schema-level assertions ──────────────────────────────────────────────────


def test_all_expected_tables_exist(raw_conn: psycopg.Connection, db_engine: Engine) -> None:
    with raw_conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE'"
        )
        names = {row["table_name"] for row in cur.fetchall()}
    expected = {
        "symbols",
        "symbol_mappings",
        "bars_1s",
        "backtest_runs",
        "optimizer_runs",
        "optimizer_trials",
    }
    assert expected.issubset(names), f"missing tables: {expected - names}"


def test_bars_1s_is_hypertable(raw_conn: psycopg.Connection, db_engine: Engine) -> None:
    with raw_conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM timescaledb_information.hypertables WHERE hypertable_name = 'bars_1s'"
        )
        assert cur.fetchone() is not None


def test_continuous_aggregates_exist(raw_conn: psycopg.Connection, db_engine: Engine) -> None:
    with raw_conn.cursor() as cur:
        cur.execute("SELECT view_name FROM timescaledb_information.continuous_aggregates")
        names = {row[0] for row in cur.fetchall()}
    assert {"bars_1m", "bars_5m", "bars_15m"}.issubset(names)


def test_compression_policy_applied(raw_conn: psycopg.Connection, db_engine: Engine) -> None:
    with raw_conn.cursor() as cur:
        cur.execute(
            "SELECT compression_enabled FROM timescaledb_information.hypertables "
            "WHERE hypertable_name = 'bars_1s'"
        )
        row = cur.fetchone()
        assert row is not None
        assert row[0] is True

    with raw_conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM timescaledb_information.jobs "
            "WHERE proc_name = 'policy_compression' AND hypertable_name = 'bars_1s'"
        )
        assert cur.fetchone() is not None, "compression policy job not registered"


# ─── Data-level assertions ────────────────────────────────────────────────────


def test_symbol_mappings_cascade_on_symbol_delete(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    sid = _insert_symbol(raw_conn, "NQ")
    with raw_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbol_mappings (symbol_id, source, source_symbol) "
            "VALUES (%s, 'projectx', 'CON.F.US.NQ.M25')",
            (sid,),
        )
        cur.execute("DELETE FROM symbols WHERE id = %s", (sid,))
        cur.execute("SELECT count(*) FROM symbol_mappings WHERE symbol_id = %s", (sid,))
        row = cur.fetchone()
        assert row is not None and row[0] == 0


def test_symbol_mappings_unique_per_source(raw_conn: psycopg.Connection, clean_data: None) -> None:
    sid = _insert_symbol(raw_conn, "CL")
    with raw_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbol_mappings (symbol_id, source, source_symbol) "
            "VALUES (%s, 'csv', 'CL=F')",
            (sid,),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            cur.execute(
                "INSERT INTO symbol_mappings (symbol_id, source, source_symbol) "
                "VALUES (%s, 'csv', 'CL=F')",
                (sid,),
            )


def test_bars_1s_high_ge_low_constraint(raw_conn: psycopg.Connection, clean_data: None) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    with raw_conn.cursor() as cur, pytest.raises(psycopg.errors.CheckViolation):
        cur.execute(
            "INSERT INTO bars_1s (time, symbol_id, open, high, low, close) "
            "VALUES (now(), %s, 100, 99, 101, 100)",
            (sid,),
        )


def test_bars_1s_insert_with_nullable_volume(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    now = datetime.now(tz=UTC).replace(microsecond=0)
    with raw_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO bars_1s (time, symbol_id, open, high, low, close) "
            "VALUES (%s, %s, 100, 100, 100, 100)",
            (now, sid),
        )
        cur.execute(
            "SELECT volume, tick_count, buy_volume, sell_volume, vwap "
            "FROM bars_1s WHERE symbol_id = %s",
            (sid,),
        )
        row = cur.fetchone()
        assert row == (None, None, None, None, None)


def test_cagg_1m_aggregates_volume_correctly(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    """Insert 60 seconds of bars, refresh the 1m CAGG, expect one aggregated row."""
    sid = _insert_symbol(raw_conn, "ES")
    base = datetime(2024, 1, 15, 9, 30, 0, tzinfo=UTC)
    rows = []
    for i in range(60):
        ts = base + timedelta(seconds=i)
        # close ramps 100.00 → 100.59, volume always 10
        close = Decimal("100.00") + Decimal(i) / 100
        rows.append((ts, sid, close, close, close, close, Decimal("10"), 1))

    with raw_conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO bars_1s (time, symbol_id, open, high, low, close, volume, tick_count) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            rows,
        )
        cur.execute(
            "CALL refresh_continuous_aggregate('bars_1m', %s, %s)",
            (base - timedelta(minutes=1), base + timedelta(minutes=2)),
        )
        cur.execute(
            "SELECT open, high, low, close, volume, tick_count, vwap "
            "FROM bars_1m WHERE symbol_id = %s AND bucket = %s",
            (sid, base),
        )
        result = cur.fetchall()

    assert len(result) == 1
    open_, high, low, close, volume, tick_count, vwap = result[0]
    assert open_ == Decimal("100.00")
    assert close == Decimal("100.59")
    assert high == Decimal("100.59")
    assert low == Decimal("100.00")
    assert volume == Decimal("600")
    assert tick_count == 60
    # VWAP = sum(close * vol) / sum(vol) = sum(close)/60 since vol is constant
    expected_vwap = sum(Decimal("100.00") + Decimal(i) / 100 for i in range(60)) / 60
    assert abs(vwap - expected_vwap) < Decimal("0.00001")


def test_cagg_nulls_propagate_when_all_volume_null(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    base = datetime(2024, 2, 1, 9, 0, 0, tzinfo=UTC)
    with raw_conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO bars_1s (time, symbol_id, open, high, low, close) "
            "VALUES (%s, %s, 100, 100, 100, 100)",
            [(base + timedelta(seconds=i), sid) for i in range(60)],
        )
        cur.execute(
            "CALL refresh_continuous_aggregate('bars_1m', %s, %s)",
            (base - timedelta(minutes=1), base + timedelta(minutes=2)),
        )
        cur.execute(
            "SELECT volume, vwap FROM bars_1m WHERE symbol_id = %s AND bucket = %s",
            (sid, base),
        )
        row = cur.fetchone()
    assert row == (None, None)


def test_backtest_run_jsonb_round_trip(raw_conn: psycopg.Connection, clean_data: None) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    params = {"fast": 10, "slow": 30, "filter": {"rsi_max": 70.5}}
    metrics = {"sharpe": 1.42, "max_dd": -0.083, "trades": 117}

    with raw_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO backtest_runs
                (strategy_name, symbol_id, start_time, end_time, params, metrics, status)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, 'completed')
            RETURNING id
            """,
            (
                "ma_crossover",
                sid,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 2, 1, tzinfo=UTC),
                json.dumps(params),
                json.dumps(metrics),
            ),
        )
        row = cur.fetchone()
        assert row is not None
        rid = row[0]

        cur.execute(
            "SELECT params->'filter'->>'rsi_max', metrics->>'sharpe' "
            "FROM backtest_runs WHERE id = %s",
            (rid,),
        )
        result = cur.fetchone()
        assert result == ("70.5", "1.42")


def test_optimizer_trial_cascades_on_run_delete(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    with raw_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO optimizer_runs
                (strategy_name, symbol_id, method, objective,
                 start_time, end_time, search_space, status)
            VALUES ('s', %s, 'grid', 'sharpe', %s, %s, '{}'::jsonb, 'completed')
            RETURNING id
            """,
            (
                sid,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 2, 1, tzinfo=UTC),
            ),
        )
        row = cur.fetchone()
        assert row is not None
        run_id = row[0]

        cur.execute(
            """
            INSERT INTO optimizer_trials
                (optimizer_run_id, trial_number, params, status)
            VALUES (%s, 0, '{"x":1}'::jsonb, 'completed')
            """,
            (run_id,),
        )
        cur.execute("DELETE FROM optimizer_runs WHERE id = %s", (run_id,))
        cur.execute("SELECT count(*) FROM optimizer_trials WHERE optimizer_run_id = %s", (run_id,))
        row = cur.fetchone()
        assert row is not None and row[0] == 0


def test_optimizer_trials_cache_key_partial_unique_index(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    """Migration 0006: only `cache_key` rows with status='completed' are
    constrained to be unique. Two completed trials with the same key
    violate; same key with one row 'failed' is allowed (the failure can
    be retried, the success is canonical)."""
    sid = _insert_symbol(raw_conn, "ES")
    with raw_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO optimizer_runs
                (strategy_name, symbol_id, method, objective,
                 start_time, end_time, search_space, status)
            VALUES ('s', %s, 'grid', 'sharpe', %s, %s, '{}'::jsonb, 'completed')
            RETURNING id
            """,
            (
                sid,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 2, 1, tzinfo=UTC),
            ),
        )
        row = cur.fetchone()
        assert row is not None
        run_id = row[0]

        # First completed trial with cache_key="K" — fine.
        cur.execute(
            """
            INSERT INTO optimizer_trials
                (optimizer_run_id, trial_number, params, status, cache_key)
            VALUES (%s, 0, '{}'::jsonb, 'completed', 'K')
            """,
            (run_id,),
        )
        # Second completed with same cache_key — must violate.
        with pytest.raises(psycopg.errors.UniqueViolation):
            cur.execute(
                """
                INSERT INTO optimizer_trials
                    (optimizer_run_id, trial_number, params, status, cache_key)
                VALUES (%s, 1, '{}'::jsonb, 'completed', 'K')
                """,
                (run_id,),
            )


def test_optimizer_trials_cache_key_failed_trial_does_not_block_completed(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    """A failed trial with `cache_key="X"` does NOT prevent a later
    completed trial from claiming the same key (the failure can be
    retried)."""
    sid = _insert_symbol(raw_conn, "ES")
    with raw_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO optimizer_runs
                (strategy_name, symbol_id, method, objective,
                 start_time, end_time, search_space, status)
            VALUES ('s', %s, 'grid', 'sharpe', %s, %s, '{}'::jsonb, 'completed')
            RETURNING id
            """,
            (
                sid,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 2, 1, tzinfo=UTC),
            ),
        )
        row = cur.fetchone()
        assert row is not None
        run_id = row[0]
        cur.execute(
            """
            INSERT INTO optimizer_trials
                (optimizer_run_id, trial_number, params, status, cache_key)
            VALUES (%s, 0, '{}'::jsonb, 'failed', 'X')
            """,
            (run_id,),
        )
        # Same cache_key, completed — must succeed.
        cur.execute(
            """
            INSERT INTO optimizer_trials
                (optimizer_run_id, trial_number, params, status, cache_key)
            VALUES (%s, 1, '{}'::jsonb, 'completed', 'X')
            """,
            (run_id,),
        )


def test_optimizer_runs_has_engine_version_column(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    with raw_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO optimizer_runs
                (strategy_name, symbol_id, method, objective,
                 start_time, end_time, search_space, status, engine_version)
            VALUES ('s', %s, 'grid', 'sharpe', %s, %s, '{}'::jsonb, 'running', '1.0')
            RETURNING id, engine_version
            """,
            (
                sid,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 2, 1, tzinfo=UTC),
            ),
        )
        row = cur.fetchone()
        assert row is not None
        assert row[1] == "1.0"


def test_status_check_constraint_rejects_unknown(
    raw_conn: psycopg.Connection, clean_data: None
) -> None:
    sid = _insert_symbol(raw_conn, "ES")
    with raw_conn.cursor() as cur, pytest.raises(psycopg.errors.CheckViolation):
        cur.execute(
            """
                INSERT INTO backtest_runs
                    (strategy_name, symbol_id, start_time, end_time, status)
                VALUES ('s', %s, %s, %s, 'queued')
                """,
            (
                sid,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 2, 1, tzinfo=UTC),
            ),
        )
