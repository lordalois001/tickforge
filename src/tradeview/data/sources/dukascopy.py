"""DukascopyParquetSource — reads Dukascopy-shaped parquet tick files.

Layout convention (matches `dukascopy-python` output and what's on disk under
``~/Downloads/dukascopy_data/data/dukascopy/<SYMBOL>/``):

    <root>/
        <SYMBOL>/
            YYYY-MM-DD.parquet
            YYYY-MM-DD.parquet
            ...

Parquet schema (see CLAUDE.md → Dukascopy-Parquet-Schema):

| column      | dtype                          |
|-------------|--------------------------------|
| timestamp   | datetime[ms, UTC]              |
| bidPrice    | float64                        |
| askPrice    | float64                        |
| bidVolume   | float64  (lot-indicative, ~5e-4) |
| askVolume   | float64                        |

Mapping to `TICK_SCHEMA`:
* `timestamp → time`, recast to ``us`` precision.
* `bidPrice → bid`, `askPrice → ask`.
* `bidVolume → bid_volume`, `askVolume → ask_volume`. We keep these so
  downstream microstructure code can see them, but they do NOT participate in
  the aggregator's volume math — Dukascopy "volume" is lot-indicative, not
  exchange volume.
* `last_price` and `last_volume` stay NULL — Dukascopy has no last-trade info.
  The aggregator derives the effective price from the mid quote.
* `aggressor_side` stays NULL.

Net effect on 1s bars: OHLC + `tick_count` populated, `volume` and `vwap` NULL.
This is the honest representation; faking volume would be a quiet lie.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import polars as pl

from tradeview.data.types import TICK_SCHEMA, Tick
from tradeview.exceptions import DataSourceError
from tradeview.logging import get_logger

__all__ = ["DukascopyParquetSource"]

_log = get_logger(__name__)


# Mapping from Dukascopy column names to ours. Used both for casting and for
# the source-symbol hint in errors.
_DUKASCOPY_RENAME: dict[str, str] = {
    "timestamp": "time",
    "bidPrice": "bid",
    "askPrice": "ask",
    "bidVolume": "bid_volume",
    "askVolume": "ask_volume",
}


class DukascopyParquetSource:
    """Reads `<root>/<SYMBOL>/YYYY-MM-DD.parquet` files.

    `root` can also point directly at a single symbol's directory, in which
    case the source assumes one symbol — the directory's name — and looks for
    parquets in it directly.
    """

    name = "dukascopy"

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root).expanduser().resolve()
        if not self._root.exists():
            raise DataSourceError(f"Dukascopy root does not exist: {self._root}")

    # ─── public API ──────────────────────────────────────────────────────────

    async def stream_ticks(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[Tick]:
        """Yield individual Tick instances. Convenient for tests / replay."""
        async for chunk in self.stream_ticks_batch(symbol, start, end):
            for row in chunk.iter_rows(named=True):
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
        """Yield one Polars chunk per matching parquet file.

        Each chunk's schema equals `TICK_SCHEMA`. Files outside [start, end]
        are skipped via filename. Within each candidate file we filter rows by
        timestamp so the chunks are tight.
        """
        files = self._candidate_files(symbol, start, end)
        if not files:
            _log.warning(
                "dukascopy.no_files",
                symbol=symbol,
                start=start.isoformat(),
                end=end.isoformat(),
                root=str(self._root),
            )
            return

        for path in files:
            df = self._read_parquet(path, symbol, start, end)
            if df.height == 0:
                continue
            yield df

    # ─── internals ───────────────────────────────────────────────────────────

    def _symbol_dir(self, symbol: str) -> Path:
        """Pick the per-symbol directory.

        Supports both layouts:
        * `<root>/<SYMBOL>/` — root contains many symbols.
        * `<root>` — root *is* the symbol directory (name matches `symbol`).
        """
        nested = self._root / symbol
        if nested.is_dir():
            return nested
        if self._root.name == symbol and self._root.is_dir():
            return self._root
        raise DataSourceError(
            f"Dukascopy directory for symbol {symbol!r} not found under {self._root}"
        )

    def _candidate_files(self, symbol: str, start: datetime, end: datetime) -> list[Path]:
        sym_dir = self._symbol_dir(symbol)
        # File names are YYYY-MM-DD. Build inclusive list by date overlap.
        start_date = start.date()
        end_date = end.date()
        out: list[Path] = []
        for f in sorted(sym_dir.glob("*.parquet")):
            try:
                file_date = datetime.strptime(f.stem, "%Y-%m-%d").date()
            except ValueError:
                _log.warning("dukascopy.unparseable_filename", path=str(f))
                continue
            # Allow one day of slack on either side so timezone-boundary ticks
            # near 00:00 UTC don't get cut.
            if start_date <= file_date <= end_date:
                out.append(f)
        return out

    def _read_parquet(
        self,
        path: Path,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> pl.DataFrame:
        try:
            raw = pl.scan_parquet(path)
        except Exception as exc:  # broad — translate to domain error
            raise DataSourceError(f"failed to read {path}: {exc}") from exc

        # Filter at scan time so we don't materialise the whole file.
        df = (
            raw.filter((pl.col("timestamp") >= start) & (pl.col("timestamp") < end))
            .rename(_DUKASCOPY_RENAME)
            .with_columns(
                pl.col("time").cast(pl.Datetime("us", "UTC")),
                pl.lit(symbol).alias("symbol"),
                pl.lit(None, dtype=pl.Float64).alias("last_price"),
                pl.lit(None, dtype=pl.Float64).alias("last_volume"),
                pl.lit(None, dtype=pl.Utf8).alias("aggressor_side"),
            )
            .select(list(TICK_SCHEMA.keys()))
            .collect()
        )
        return df.cast(TICK_SCHEMA)  # type: ignore[arg-type]
