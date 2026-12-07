"""Shared `asyncpg` pool factory.

All DB-using modules go through this so connection parameters come from one
place (`Settings.database.dsn`).

`numeric_as_float=True` (default) installs a text codec that decodes Postgres
`NUMERIC` columns as Python `float`. Polars Float64 and our domain types are
floats, and round-tripping `Decimal → str → float` at every call site is
noisy. We pay the conversion once on pool init. The codec is lossy at the
last decimal places — fine for OHLC stored as `NUMERIC(20,10)` (well inside
IEEE 754 double).

The catch: the text codec disables `COPY` for `NUMERIC` columns (COPY uses
the binary protocol). Write-heavy callers — `IngestionPipeline` — pass
`numeric_as_float=False` so they keep the binary encoder.
"""

from __future__ import annotations

from typing import Any

import asyncpg

from tickforge.config import get_settings

__all__ = ["create_pool"]


async def _init_numeric_as_float(conn: asyncpg.Connection) -> None:
    """Tell asyncpg to decode NUMERIC as Python float instead of Decimal."""
    await conn.set_type_codec(
        "numeric",
        encoder=str,
        decoder=float,
        schema="pg_catalog",
        format="text",
    )


async def create_pool(
    *,
    dsn: str | None = None,
    min_size: int = 1,
    max_size: int = 4,
    numeric_as_float: bool = True,
    **kwargs: Any,
) -> asyncpg.Pool:
    """Create an asyncpg pool against `Settings.database.dsn`.

    Set `numeric_as_float=False` for pools that need `COPY` on numeric
    columns (the text codec disables binary COPY).
    """
    if dsn is None:
        dsn = get_settings().database.dsn
    init = _init_numeric_as_float if numeric_as_float else None
    return await asyncpg.create_pool(
        dsn=dsn,
        min_size=min_size,
        max_size=max_size,
        init=init,
        **kwargs,
    )
