"""compression policy on bars_1s

Revision ID: 0005
Revises: 0004
Create Date: 2026-05-19

Compress 1s bars older than 7 days, segmenting by `symbol_id` (so queries that
filter on a single symbol still hit a tight slice). Last because the policy is
time-delayed and we don't want it interfering with migration tests that insert
test data and immediately read it back.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE bars_1s SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = 'symbol_id',
            timescaledb.compress_orderby   = 'time DESC'
        )
        """
    )
    op.execute("SELECT add_compression_policy('bars_1s', INTERVAL '7 days')")


def downgrade() -> None:
    op.execute("SELECT remove_compression_policy('bars_1s', if_exists => TRUE)")
    # Decompress everything before we can clear the compression settings.
    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                chunk regclass;
            BEGIN
                FOR chunk IN
                    SELECT format('%I.%I', chunk_schema, chunk_name)::regclass
                    FROM timescaledb_information.chunks
                    WHERE hypertable_name = 'bars_1s' AND is_compressed
                LOOP
                    PERFORM decompress_chunk(chunk);
                END LOOP;
            END $$;
            """
        )
    )
    op.execute(
        """
        ALTER TABLE bars_1s SET (
            timescaledb.compress = false
        )
        """
    )
