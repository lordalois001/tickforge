"""backtest_runs + optimizer_runs + optimizer_trials

Revision ID: 0004
Revises: 0003
Create Date: 2026-05-19

Skeleton tables for run persistence. JSONB for `params` and `metrics` so we
don't have to migrate every time a strategy or metric is added — Phase 5b will
firm up the schema if a richer query model becomes necessary.

* `backtest_runs`     — one row per backtest invocation (manual or via optimizer)
* `optimizer_runs`    — one row per optimizer launch (grid/random/bayesian)
* `optimizer_trials`  — one row per trial inside an optimizer run, FK to both
                        `optimizer_runs` (parent) and `backtest_runs` (the
                        materialized backtest that produced its result).

Status is a plain TEXT column with values `running|completed|failed` — enforced
by a CHECK constraint so we can extend it later without a typed enum migration.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_STATUSES = ("running", "completed", "failed")


def upgrade() -> None:
    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("strategy_name", sa.Text(), nullable=False),
        sa.Column("strategy_version", sa.Text(), nullable=True),
        sa.Column(
            "symbol_id",
            sa.Integer(),
            sa.ForeignKey("symbols.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("start_time", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("end_time", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "params", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "metrics", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'running'"),
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN " + str(_STATUSES),
            name="ck_backtest_runs_status",
        ),
        sa.CheckConstraint(
            "end_time > start_time",
            name="ck_backtest_runs_time_range",
        ),
    )
    op.create_index("ix_backtest_runs_strategy", "backtest_runs", ["strategy_name"])
    op.create_index("ix_backtest_runs_status", "backtest_runs", ["status"])
    op.create_index("ix_backtest_runs_symbol_id", "backtest_runs", ["symbol_id"])

    op.create_table(
        "optimizer_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("strategy_name", sa.Text(), nullable=False),
        sa.Column("strategy_version", sa.Text(), nullable=True),
        sa.Column(
            "symbol_id",
            sa.Integer(),
            sa.ForeignKey("symbols.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "method",
            sa.Text(),
            nullable=False,
            comment="grid|random|bayesian",
        ),
        sa.Column(
            "objective",
            sa.Text(),
            nullable=False,
            comment="sharpe|calmar|custom name",
        ),
        sa.Column("start_time", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("end_time", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "search_space",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("best_params", postgresql.JSONB(), nullable=True),
        sa.Column("best_metrics", postgresql.JSONB(), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'running'"),
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN " + str(_STATUSES),
            name="ck_optimizer_runs_status",
        ),
        sa.CheckConstraint(
            "end_time > start_time",
            name="ck_optimizer_runs_time_range",
        ),
    )
    op.create_index("ix_optimizer_runs_strategy", "optimizer_runs", ["strategy_name"])
    op.create_index("ix_optimizer_runs_status", "optimizer_runs", ["status"])

    op.create_table(
        "optimizer_trials",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "optimizer_run_id",
            sa.BigInteger(),
            sa.ForeignKey("optimizer_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "backtest_run_id",
            sa.BigInteger(),
            sa.ForeignKey("backtest_runs.id", ondelete="CASCADE"),
            nullable=True,
            comment="Set once the underlying backtest is persisted",
        ),
        sa.Column(
            "trial_number",
            sa.Integer(),
            nullable=False,
            comment="0-based ordinal within the optimizer run",
        ),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column(
            "metrics", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("objective_value", sa.Float(), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'running'"),
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "optimizer_run_id",
            "trial_number",
            name="uq_optimizer_trials_run_trial",
        ),
        sa.CheckConstraint(
            "status IN " + str(_STATUSES),
            name="ck_optimizer_trials_status",
        ),
    )
    op.create_index(
        "ix_optimizer_trials_run",
        "optimizer_trials",
        ["optimizer_run_id"],
    )
    op.create_index(
        "ix_optimizer_trials_objective",
        "optimizer_trials",
        ["optimizer_run_id", sa.text("objective_value DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_optimizer_trials_objective", table_name="optimizer_trials")
    op.drop_index("ix_optimizer_trials_run", table_name="optimizer_trials")
    op.drop_table("optimizer_trials")

    op.drop_index("ix_optimizer_runs_status", table_name="optimizer_runs")
    op.drop_index("ix_optimizer_runs_strategy", table_name="optimizer_runs")
    op.drop_table("optimizer_runs")

    op.drop_index("ix_backtest_runs_symbol_id", table_name="backtest_runs")
    op.drop_index("ix_backtest_runs_status", table_name="backtest_runs")
    op.drop_index("ix_backtest_runs_strategy", table_name="backtest_runs")
    op.drop_table("backtest_runs")
