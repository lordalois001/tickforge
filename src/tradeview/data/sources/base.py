"""`DataSource` Protocol — one interface for every tick provider.

Per CLAUDE.md → Architektur-Prinzipien → Daten-Layer: higher layers never
import a source's concrete class. They take a `DataSource` and call
`stream_ticks` / `stream_ticks_batch` / `symbol_info`. Quellen-spezifische
Logik lebt nur in der jeweiligen `DataSource`-Implementierung.

Two yield modes:

* `stream_ticks(symbol, start, end)` — async iterator over `Tick` objects.
  For live streams and small historic queries. Cheap to consume one tick
  at a time, expensive at scale (Python object churn).
* `stream_ticks_batch(symbol, start, end)` — async iterator over Polars
  `DataFrame` chunks (each in `TICK_SCHEMA`). For bulk historic ingest.
  Sources read parquet/CSV in their native chunked shape; we never
  materialise multi-GB DataFrames in memory.

Sources must guarantee:

* time is UTC and monotonically non-decreasing within a single stream call.
* `symbol` on each Tick / row equals the canonical name (mapped from the
  source-specific ticker exactly once at the source boundary).
* Volume / aggressor fields follow CLAUDE.md → Volumen-Semantik —
  `None`/`null` for "unknown", never `0`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Protocol, runtime_checkable

import polars as pl

from tradeview.data.types import SymbolInfo, Tick

__all__ = ["DataSource"]


@runtime_checkable
class DataSource(Protocol):
    """Common interface for every tick provider."""

    name: str
    """Stable identifier, e.g. ``"dukascopy"``, ``"csv"``, ``"projectx"``.

    Used to look up source-specific tickers in `symbol_mappings` and to
    tag log lines.
    """

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        """Return symbol metadata (tick size/value/asset class).

        Raises `SymbolNotFoundError` if the canonical symbol isn't known to
        this source. The error message must include an actionable
        `tradeview symbols add` command — `SymbolNotFoundError` already
        renders that.
        """
        ...

    def stream_ticks(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[Tick]:
        """Yield ticks for `symbol` in [start, end), one at a time.

        Returns the async iterator directly (not `async`-`def`) so that
        callers can pass it to `async for` without a redundant `await`.
        Implementations are typically `async def` generators internally.
        """
        ...

    def stream_ticks_batch(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[pl.DataFrame]:
        """Yield ticks for `symbol` in [start, end) as Polars chunks.

        Each chunk's schema equals `TICK_SCHEMA`. Chunk sizes are an
        implementation detail — typically one chunk per source file (one
        day for Dukascopy, one CSV for the CSV source).
        """
        ...
