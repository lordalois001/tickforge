"""Integration-test fixtures.

**CRITICAL — production data safety**: this conftest forces a dedicated
``tickforge_test`` database for the entire integration test session,
**before** any settings or repository code reads the environment. The
previous version of this file ran ``alembic downgrade base`` against
whatever ``DB_NAME`` happened to be configured — and the ``downgrade``
chain drops the ``bars_1s`` hypertable. On the dev machine that was the
user's production data (40 M+ bars of ingested NQ_100). Re-ingestion
takes 30-60 minutes per incident.

Hard rules now:

1. ``DB_NAME`` is overridden to ``tickforge_test`` before
   ``tickforge.config.get_settings()`` is ever called.
2. The test database is created if missing (via a maintenance
   connection to the ``postgres`` system database with the same
   credentials).
3. A safety guard at session-start asserts the resolved DB name ends in
   ``_test`` — a misconfiguration that points at production fails
   *loudly*, not silently.
4. The migrations run ``downgrade`` → ``base`` only against the test
   DB, never against the user's working DB.

Integration tests skip gracefully when no DB host is reachable so
unit-only runs aren't blocked.
"""

from __future__ import annotations

import contextlib
import os
import socket
from collections.abc import Generator

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

# ─── Step 1 — override DB_NAME before tickforge.config is imported ──────────
#
# The settings module evaluates pydantic-settings classes at import time;
# any later mutation of ``os.environ`` won't be picked up by an already-
# imported Settings instance. Set the env var BEFORE the `from
# tickforge.config import get_settings` line below.
#
# We accept an explicit override via TICKFORGE_TEST_DB_NAME for CI setups
# that want a different test DB name; default is `tickforge_test`.
_TEST_DB_NAME = os.environ.setdefault("TICKFORGE_TEST_DB_NAME", "tickforge_test")
os.environ["DB_NAME"] = _TEST_DB_NAME

from tickforge.config import get_settings  # noqa: E402

# Clear the lru_cache in case something already imported and cached it.
with contextlib.suppress(AttributeError):
    get_settings.cache_clear()

pytestmark = pytest.mark.integration


# ─── Step 2 — safety guard: DB name MUST be a test DB ───────────────────────
#
# Belt and braces. If `DB_NAME` env var or `.env` configuration ever
# bypasses the override above, the assertion fails loudly at session
# start rather than letting `downgrade base` shred production data.


def _assert_test_db() -> None:
    s = get_settings()
    name = s.database.name
    if not name.endswith("_test"):
        msg = (
            f"REFUSING TO RUN integration tests against database {name!r} — "
            "the suite runs `alembic downgrade base` which drops the bars_1s "
            "hypertable. Set DB_NAME to a *_test database (e.g. "
            "'tickforge_test') or override TICKFORGE_TEST_DB_NAME."
        )
        raise RuntimeError(msg)


_assert_test_db()


def _db_reachable() -> bool:
    s = get_settings()
    try:
        with socket.create_connection((s.database.host, s.database.port), timeout=1):
            return True
    except OSError:
        return False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip everything in tests/integration/ when the DB isn't reachable."""
    if _db_reachable():
        return
    skip_marker = pytest.mark.skip(reason="TimescaleDB not reachable")
    for item in items:
        if "integration" in item.nodeid:
            item.add_marker(skip_marker)


# ─── Step 3 — ensure the test database exists ────────────────────────────────


def _maintenance_dsn() -> str:
    """DSN to the `postgres` system database, used for CREATE DATABASE."""
    s = get_settings()
    pw = s.database.password.get_secret_value()
    return f"postgresql://{s.database.user}:{pw}@{s.database.host}:{s.database.port}/postgres"


def _ensure_test_db_exists() -> None:
    """Create the test DB if it isn't there yet. Idempotent."""
    s = get_settings()
    target = s.database.name
    # The `postgres` connection is autocommit because CREATE DATABASE
    # can't run inside a transaction block.
    try:
        with psycopg.connect(_maintenance_dsn(), autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target,))
            row = cur.fetchone()
            if row is None:
                cur.execute(f'CREATE DATABASE "{target}"')
                # TimescaleDB extension is per-database; install it on
                # the freshly-created DB so the migrations can use
                # `create_hypertable`. Connect to the new DB for this.
                with (
                    psycopg.connect(s.database.dsn, autocommit=True) as new_conn,
                    new_conn.cursor() as new_cur,
                ):
                    new_cur.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    except psycopg.OperationalError:
        # DB host unreachable — collection_modifyitems above will skip
        # the integration tests; nothing more we can do here.
        pass


_ensure_test_db_exists()


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    cfg = Config("alembic.ini")
    # Force alembic to use the (overridden) settings sync URL — the
    # alembic.ini ships with a placeholder.
    cfg.set_main_option("sqlalchemy.url", get_settings().database.sync_url)
    return cfg


@pytest.fixture(scope="session")
def db_engine(alembic_config: Config) -> Generator[Engine, None, None]:
    """Run migrations down-to-base + up-to-head against the *test* DB.

    The test DB was created in `_ensure_test_db_exists()` above; the
    downgrade-then-upgrade pattern resets it to a clean state per
    session. **Safe** to run because the DB name was asserted to end
    in `_test` at module-import time.
    """
    s = get_settings()
    engine = create_engine(s.database.sync_url, future=True)

    # Reset to a clean slate. `downgrade` to base no-ops if nothing applied,
    # and raises if the alembic_version table doesn't exist yet — either is fine.
    with contextlib.suppress(Exception):
        command.downgrade(alembic_config, "base")

    command.upgrade(alembic_config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def raw_conn() -> Generator[psycopg.Connection, None, None]:
    """psycopg sync connection (autocommit) for raw introspection queries."""
    s = get_settings()
    conn = psycopg.connect(s.database.dsn, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()
