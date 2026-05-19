"""symbols + symbol_mappings + TimescaleDB extension

Revision ID: 0001
Revises:
Create Date: 2026-05-19

Bootstraps the data model:

* enables the `timescaledb` extension (needed by 0002 onward),
* `symbols` is the canonical instrument table (e.g. ES, NQ, EURUSD),
* `symbol_mappings` maps source-specific tickers (ProjectX, MT5, CSV) to a
  canonical symbol so the rest of the app never needs source-specific logic.

The mapping table has a unique constraint on (source, source_symbol) so each
external ticker resolves to exactly one canonical symbol per source.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")

    op.create_table(
        "symbols",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("symbol", sa.Text(), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "asset_class",
            sa.Text(),
            nullable=False,
            comment="future|forex|equity|crypto|index",
        ),
        sa.Column(
            "tick_size",
            sa.Numeric(20, 10),
            nullable=False,
            comment="Minimum price increment",
        ),
        sa.Column(
            "tick_value",
            sa.Numeric(20, 10),
            nullable=False,
            comment="Currency value of one tick",
        ),
        sa.Column("currency", sa.Text(), nullable=False, server_default="USD"),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "symbol_mappings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "symbol_id",
            sa.Integer(),
            sa.ForeignKey("symbols.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source",
            sa.Text(),
            nullable=False,
            comment="projectx|mt5|csv|...",
        ),
        sa.Column(
            "source_symbol",
            sa.Text(),
            nullable=False,
            comment="The ticker as the source knows it",
        ),
        sa.Column("metadata", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("source", "source_symbol", name="uq_symbol_mappings_source_ticker"),
    )

    op.create_index(
        "ix_symbol_mappings_symbol_id",
        "symbol_mappings",
        ["symbol_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_symbol_mappings_symbol_id", table_name="symbol_mappings")
    op.drop_table("symbol_mappings")
    op.drop_table("symbols")
    # Don't drop the extension on downgrade — other DBs / schemas may rely on it.
