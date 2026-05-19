"""bars_1s hypertable with volume fields

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-19

The base data table — one row per (symbol, second).

* OHLC columns are NUMERIC for exact arithmetic (no float drift in long backtests).
* `volume`, `tick_count`, `buy_volume`, `sell_volume`, `vwap` are nullable
  because not every source delivers them (e.g. CSV often only has total volume,
  ProjectX Level 2 has all of them, MT5 may have tick_count only).
* Primary key is `(symbol_id, time)` — required for TimescaleDB hypertables
  whose time column must participate in every unique index.

The continuous aggregates in 0003 read from this table.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bars_1s",
        sa.Column("time", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "symbol_id",
            sa.Integer(),
            sa.ForeignKey("symbols.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("open", sa.Numeric(20, 10), nullable=False),
        sa.Column("high", sa.Numeric(20, 10), nullable=False),
        sa.Column("low", sa.Numeric(20, 10), nullable=False),
        sa.Column("close", sa.Numeric(20, 10), nullable=False),
        sa.Column("volume", sa.Numeric(28, 10), nullable=True),
        sa.Column("tick_count", sa.Integer(), nullable=True),
        sa.Column("buy_volume", sa.Numeric(28, 10), nullable=True),
        sa.Column("sell_volume", sa.Numeric(28, 10), nullable=True),
        sa.Column(
            "vwap",
            sa.Numeric(20, 10),
            nullable=True,
            comment="Volume-weighted average price over the bar",
        ),
        sa.PrimaryKeyConstraint("symbol_id", "time", name="pk_bars_1s"),
        sa.CheckConstraint("high >= low", name="ck_bars_1s_high_ge_low"),
        sa.CheckConstraint("high >= open", name="ck_bars_1s_high_ge_open"),
        sa.CheckConstraint("high >= close", name="ck_bars_1s_high_ge_close"),
        sa.CheckConstraint("low <= open", name="ck_bars_1s_low_le_open"),
        sa.CheckConstraint("low <= close", name="ck_bars_1s_low_le_close"),
        sa.CheckConstraint(
            "volume IS NULL OR volume >= 0",
            name="ck_bars_1s_volume_non_negative",
        ),
    )

    # Promote to a hypertable. 1 day chunks fit nicely for 1s data
    # (about 86_400 rows per symbol per chunk).
    op.execute(
        """
        SELECT create_hypertable(
            'bars_1s',
            'time',
            chunk_time_interval => INTERVAL '1 day',
            if_not_exists => TRUE
        )
        """
    )

    # Lookup by (symbol_id, time DESC) — typical "latest N bars for symbol" path.
    op.create_index(
        "ix_bars_1s_symbol_time_desc",
        "bars_1s",
        ["symbol_id", sa.text("time DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_bars_1s_symbol_time_desc", table_name="bars_1s")
    op.drop_table("bars_1s")
