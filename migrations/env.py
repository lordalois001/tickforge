"""Alembic environment.

Runs migrations against the URL from `tickforge.config.Settings` (env / `.env`).
We use the sync psycopg URL because Alembic's own migration scripts are sync —
the application code uses asyncpg, but DDL through Alembic stays sync for
simplicity. CAGGs / hypertables need autocommit at the connection level, so
they are emitted via `op.execute` blocks rather than ORM ops.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from tickforge.config import get_settings

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Inject our DB URL from Settings — single source of truth.
config.set_main_option("sqlalchemy.url", get_settings().database.sync_url)

# Project has no SQLAlchemy ORM models yet — all DDL is hand-rolled in
# migration files. Set target_metadata when ORM models exist.
target_metadata = None


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing — used for review / CI dry-run."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations with a live DB connection."""
    section = config.get_section(config.config_ini_section, {})
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
