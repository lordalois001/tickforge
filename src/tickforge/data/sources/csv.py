"""CSVSource — reads tick CSVs into `TICK_SCHEMA`.

Phase 1b is tick-CSV only (bar-CSV import will live in the BarRepository in
Phase 1e). Two recognised schemas plus an explicit override:

* ``mt5tick`` — the MetaTrader 5 tick export
  (``time,bid,ask,last,volume,flags``). Detected by the presence of the
  ``last`` and ``flags`` headers.
* ``generic_tick`` — any subset of ``time/timestamp/datetime``,
  ``bid``, ``ask``, ``last`` / ``last_price``, ``last_volume`` / ``volume``,
  ``bid_volume``, ``ask_volume``, ``aggressor_side``. Header case is
  normalised; missing columns become NULL.

Pass `schema="mt5tick"` etc. to skip auto-detection.

The CSV may contain rows for many symbols or one. The caller passes the
canonical symbol — the source tags every emitted row with it. (CSV files
typically don't carry the symbol, and where they do it's broker-specific;
we do the canonical mapping at the boundary.)
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Literal

import polars as pl

from tickforge.data.types import TICK_SCHEMA, Tick
from tickforge.exceptions import DataSourceError
from tickforge.logging import get_logger

__all__ = ["CSVSchema", "CSVSource"]

_log = get_logger(__name__)


CSVSchema = Literal["mt5tick", "generic_tick"]


# Column aliases mapped to canonical Tick fields. Lower-cased before lookup.
_ALIASES: dict[str, str] = {
    "time": "time",
    "timestamp": "time",
    "datetime": "time",
    "bid": "bid",
    "bidprice": "bid",
    "ask": "ask",
    "askprice": "ask",
    "last": "last_price",
    "last_price": "last_price",
    "lastprice": "last_price",
    "price": "last_price",
    "volume": "last_volume",
    "last_volume": "last_volume",
    "lastvolume": "last_volume",
    "bid_volume": "bid_volume",
    "bidvolume": "bid_volume",
    "ask_volume": "ask_volume",
    "askvolume": "ask_volume",
    "aggressor": "aggressor_side",
    "aggressor_side": "aggressor_side",
    "side": "aggressor_side",
}


class CSVSource:
    """Reads a single tick CSV into `TICK_SCHEMA` chunks.

    The file is loaded eagerly in one chunk — most tick CSVs are <500 MB and
    fit comfortably. Streaming for huge files is a Phase-1c concern.
    """

    name = "csv"

    def __init__(self, path: Path | str, *, schema: CSVSchema | None = None) -> None:
        self._path = Path(path).expanduser().resolve()
        if not self._path.exists():
            raise DataSourceError(f"CSV file does not exist: {self._path}")
        if not self._path.is_file():
            raise DataSourceError(f"CSV path is not a file: {self._path}")
        self._schema_hint = schema

    # ─── public API ──────────────────────────────────────────────────────────

    async def stream_ticks(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[Tick]:
        async for df in self.stream_ticks_batch(symbol, start, end):
            for row in df.iter_rows(named=True):
                yield Tick(
                    time=row["time"],
                    symbol=row["symbol"],
                    bid=row["bid"],
                    ask=row["ask"],
                    last_price=row["last_price"],
                    last_volume=row["last_volume"],
                    bid_volume=row["bid_volume"],
                    ask_volume=row["ask_volume"],
                    aggressor_side=row["aggressor_side"],
                )

    async def stream_ticks_batch(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[pl.DataFrame]:
        df = self._read(symbol, start, end)
        if df.height > 0:
            yield df

    # ─── internals ───────────────────────────────────────────────────────────

    def _read(self, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
        try:
            raw = pl.read_csv(self._path, try_parse_dates=True)
        except Exception as exc:
            raise DataSourceError(f"failed to read {self._path}: {exc}") from exc

        schema_name = self._schema_hint or _detect_schema(raw.columns)
        _log.info(
            "csv.read",
            path=str(self._path),
            symbol=symbol,
            rows=raw.height,
            detected_schema=schema_name,
        )
        mapped = _normalise(raw, schema_name)

        return (
            mapped.filter((pl.col("time") >= start) & (pl.col("time") < end))
            .with_columns(
                pl.col("time").cast(pl.Datetime("us", "UTC")),
                pl.lit(symbol).alias("symbol"),
            )
            .select(list(TICK_SCHEMA.keys()))
            .cast(TICK_SCHEMA)  # type: ignore[arg-type]
        )


def _detect_schema(columns: list[str]) -> CSVSchema:
    lower = {c.lower() for c in columns}
    if "last" in lower and "flags" in lower:
        return "mt5tick"
    return "generic_tick"


def _normalise(df: pl.DataFrame, schema: CSVSchema) -> pl.DataFrame:
    """Rename / synthesise columns until the frame has every TICK_SCHEMA field
    except `symbol` (which the caller adds with their canonical name)."""
    lower_to_orig = {c.lower(): c for c in df.columns}
    rename: dict[str, str] = {}
    for low, orig in lower_to_orig.items():
        if low in _ALIASES:
            rename[orig] = _ALIASES[low]

    out = df.rename(rename)

    if "time" not in out.columns:
        raise DataSourceError(
            f"CSV must include a time/timestamp/datetime column; got {df.columns}"
        )

    # Make sure the time column is a UTC datetime — polars's try_parse_dates
    # gives us a naive datetime[us]; assume UTC if no tz info present.
    time_dtype = out["time"].dtype
    if isinstance(time_dtype, pl.Datetime):
        if time_dtype.time_zone is None:
            out = out.with_columns(pl.col("time").dt.replace_time_zone("UTC"))
    else:
        # Fall back to explicit parsing.
        out = out.with_columns(pl.col("time").str.to_datetime(time_zone="UTC"))

    # Fill in any missing optional columns with NULLs of the right dtype.
    for col, dtype in TICK_SCHEMA.items():
        if col in ("time", "symbol"):
            continue
        if col not in out.columns:
            out = out.with_columns(pl.lit(None, dtype=dtype).alias(col))

    # MT5 tick "flags" / other foreign columns are dropped on the select in
    # the caller (it picks the TICK_SCHEMA keys explicitly), so no work here.
    return out
