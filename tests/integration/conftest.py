"""Integration-test fixtures.

Brings up a fresh schema in the configured TimescaleDB before each test
session by running Alembic down-to-base + up-to-head. Skips integration tests
gracefully when no DB is reachable so unit-only runs aren't blocked.
"""

from __future__ import annotations

import contextlib
import socket
from collections.abc import Generator

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from tradeview.config import get_settings

pytestmark = pytest.mark.integration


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


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    cfg = Config("alembic.ini")
    return cfg


@pytest.fixture(scope="session")
def db_engine(alembic_config: Config) -> Generator[Engine, None, None]:
    """Run migrations down-to-base + up-to-head against the configured DB."""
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
