"""cache_key on optimizer_trials + engine_version on optimizer_runs

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-21

Phase 5b: trial-result caching.

* `optimizer_trials.cache_key` — SHA-256 hex digest covering everything
  that determines a trial outcome (strategy name+version, symbol, time
  range, params, engine version, initial cash). See
  `tradeview.optimization.trial.compute_cache_key` for the canonical
  recipe.
* Partial unique index on `cache_key` for `WHERE cache_key IS NOT NULL
  AND status = 'completed'` — only completed trials are cache-eligible,
  and the index lets the optimizer look up "is this point already
  computed?" in O(log n). Two simultaneous in-flight trials of the same
  params don't conflict (one will land first, the other will re-use).
* `optimizer_runs.engine_version` — sealed at run start. On resume, the
  current engine version is compared and a mismatch hard-fails the
  resume (Phase 5b plan adjustment #2 — Strategy.version too, but that
  one is enforced at the application layer via the cache_key
  invalidation).

Both columns are nullable to keep this migration backwards-compatible
with rows created by Phase 0's skeleton tables — anything written
without a cache_key just stays uncached forever.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "optimizer_trials",
        sa.Column("cache_key", sa.Text(), nullable=True),
    )
    # Partial unique index: a given cache_key may appear at most once
    # among completed trials. Failed / running / cached rows don't
    # participate, so a re-run of a failed trial doesn't conflict.
    op.create_index(
        "uq_optimizer_trials_cache_key",
        "optimizer_trials",
        ["cache_key"],
        unique=True,
        postgresql_where=sa.text("cache_key IS NOT NULL AND status = 'completed'"),
    )

    op.add_column(
        "optimizer_runs",
        sa.Column("engine_version", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("optimizer_runs", "engine_version")
    op.drop_index("uq_optimizer_trials_cache_key", table_name="optimizer_trials")
    op.drop_column("optimizer_trials", "cache_key")
