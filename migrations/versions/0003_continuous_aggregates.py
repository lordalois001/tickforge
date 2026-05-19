"""continuous aggregates for 1m / 5m / 15m

Revision ID: 0003
Revises: 0002
Create Date: 2026-05-19

Higher timeframes are not stored — they are derived on-demand from `bars_1s`
via TimescaleDB Continuous Aggregates (CAGGs). This keeps writes simple
(one place to ingest) while still giving us fast aggregate reads.

Volume aggregation:
* `volume`, `tick_count`, `buy_volume`, `sell_volume` are summed.
* `vwap` is recomputed as `sum(close * volume) / sum(volume)` over the window.
  When `volume` is NULL on every input row, the resulting `vwap` is NULL too.
* `volume` itself is `NULL` if all underlying rows had NULL volume — we
  preserve "no info" rather than collapsing it to 0.

Refresh policy: every CAGG refreshes every minute, looking back 2 days. The
"forming" bar that's currently incomplete is built in Python by the BarBuilder
(see `tradeview.data.aggregation`), not by the CAGG.

NOTE on transactions: CAGG creation needs autocommit. We commit the wrapping
transaction first, run the DDL on the raw DBAPI connection in autocommit mode,
then let Alembic open a fresh transaction for any follow-up work.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Volume-summing aggregate template — emits NULL when all inputs are NULL.
_AGG_SELECT = """
        time_bucket(INTERVAL '{bucket}', time) AS bucket,
        symbol_id,
        FIRST(open, time)                       AS open,
        MAX(high)                               AS high,
        MIN(low)                                AS low,
        LAST(close, time)                       AS close,
        SUM(volume)                             AS volume,
        SUM(tick_count)                         AS tick_count,
        SUM(buy_volume)                         AS buy_volume,
        SUM(sell_volume)                        AS sell_volume,
        CASE
            WHEN SUM(volume) IS NULL OR SUM(volume) = 0
            THEN NULL
            ELSE SUM(close * volume) / SUM(volume)
        END                                     AS vwap
"""


def _cagg_sql(view: str, bucket: str) -> str:
    return f"""
    CREATE MATERIALIZED VIEW {view}
    WITH (timescaledb.continuous) AS
    SELECT
        {_AGG_SELECT.format(bucket=bucket)}
    FROM bars_1s
    GROUP BY bucket, symbol_id
    WITH NO DATA
    """


_VIEWS = [
    ("bars_1m", "1 minute"),
    ("bars_5m", "5 minutes"),
    ("bars_15m", "15 minutes"),
]


def upgrade() -> None:
    # CAGGs must be created outside a transaction. Close the wrapping tx,
    # run DDL on the raw connection, then hand control back to Alembic.
    conn = op.get_bind()
    conn.execute(sa.text("COMMIT"))

    for view, bucket in _VIEWS:
        conn.execute(sa.text(_cagg_sql(view, bucket)))
        conn.execute(
            sa.text(
                f"""
                SELECT add_continuous_aggregate_policy(
                    '{view}',
                    start_offset => INTERVAL '2 days',
                    end_offset   => INTERVAL '1 minute',
                    schedule_interval => INTERVAL '1 minute'
                )
                """
            )
        )

    conn.execute(sa.text("BEGIN"))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("COMMIT"))
    for view, _ in reversed(_VIEWS):
        conn.execute(sa.text(f"DROP MATERIALIZED VIEW IF EXISTS {view}"))
    conn.execute(sa.text("BEGIN"))
