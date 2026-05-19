"""Core domain types for the data layer.

Per CLAUDE.md architecture invariants:
* High-frequency types (Tick, Bar) are `@dataclass(frozen=True, slots=True)`.
* Polars is the primary transport between components, so we expose the matching
  schemas (`TICK_SCHEMA`, `BAR_SCHEMA`) as a single source of truth.
* `None` / NULL means "unknown" — never `0` as a stand-in. The aggregator and DB
  layer propagate NULLs faithfully.

Sources fill whichever Tick fields they actually deliver. The aggregator decides
the effective price for OHLC as `last_price if not None else (bid + ask) / 2`;
keeping bid/ask separately on the Tick preserves them for downstream
microstructure / spread analysis.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final, Literal

import polars as pl

__all__ = [
    "BAR_SCHEMA",
    "TICK_SCHEMA",
    "AggressorSide",
    "AssetClass",
    "Bar",
    "SymbolInfo",
    "Tick",
    "Timeframe",
]


type AggressorSide = Literal["buy", "sell"]


class AssetClass(StrEnum):
    FUTURE = "future"
    FOREX = "forex"
    EQUITY = "equity"
    CRYPTO = "crypto"
    INDEX = "index"


class Timeframe(StrEnum):
    """Supported bar timeframes.

    1s is the canonical storage timeframe (`bars_1s` hypertable). The higher
    timeframes are TimescaleDB continuous aggregates — strategies request them
    by Timeframe value and read from the corresponding CAGG.
    """

    S1 = "1s"
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"

    @property
    def seconds(self) -> int:
        return _TIMEFRAME_SECONDS[self]

    @classmethod
    def from_seconds(cls, seconds: int) -> Timeframe:
        for tf, sec in _TIMEFRAME_SECONDS.items():
            if sec == seconds:
                return tf
        raise ValueError(f"No Timeframe matches {seconds} seconds")


_TIMEFRAME_SECONDS: Final[dict[Timeframe, int]] = {
    Timeframe.S1: 1,
    Timeframe.M1: 60,
    Timeframe.M5: 300,
    Timeframe.M15: 900,
}


@dataclass(frozen=True, slots=True)
class Tick:
    """One tick from any source.

    Sources only populate the fields they actually deliver:
    * Dukascopy → `bid`, `ask`, `bid_volume`, `ask_volume`; no `last_price`,
      no `aggressor_side`.
    * ProjectX Level-2 → `last_price`, `last_volume`, `aggressor_side`; bid/ask
      if present in the feed.
    * Most tick CSVs → `bid`, `ask` and optionally `last_price`.

    The aggregator chooses an effective price (`last_price` ?? mid) at
    aggregation time, so the Tick keeps the raw signal intact.
    """

    time: datetime
    symbol: str
    bid: float | None = None
    ask: float | None = None
    last_price: float | None = None
    last_volume: float | None = None
    bid_volume: float | None = None
    ask_volume: float | None = None
    aggressor_side: AggressorSide | None = None


@dataclass(frozen=True, slots=True)
class Bar:
    """One OHLC bar at a specific timeframe.

    `volume`, `tick_count`, `buy_volume`, `sell_volume`, `vwap` are optional —
    NULL on the DB side means "unknown" and is preserved end-to-end. Callers
    must never substitute `0` for missing data.

    `time` is the start of the bucket (UTC). `timeframe` is the bucket size.
    """

    time: datetime
    symbol: str
    timeframe: Timeframe
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    tick_count: int | None = None
    buy_volume: float | None = None
    sell_volume: float | None = None
    vwap: float | None = None


@dataclass(frozen=True, slots=True)
class SymbolInfo:
    """Canonical symbol description matching the `symbols` table.

    `symbol` is the canonical name (e.g. `NQ_100`, `EUR_USD`, `ES`) — broker-
    specific tickers live in `symbol_mappings` and never enter user code.
    """

    symbol: str
    asset_class: AssetClass
    tick_size: float
    tick_value: float
    description: str | None = None
    currency: str = "USD"


# ─── Polars schemas ──────────────────────────────────────────────────────────
#
# Single source of truth for tick/bar DataFrame shape between sources, the
# aggregator, and the ingestion pipeline. Sources cast their input to
# TICK_SCHEMA before yielding; the aggregator promises to emit BAR_SCHEMA.

TICK_SCHEMA: Final[dict[str, pl.DataType]] = {
    "time": pl.Datetime("us", "UTC"),
    "symbol": pl.Utf8(),
    "bid": pl.Float64(),
    "ask": pl.Float64(),
    "last_price": pl.Float64(),
    "last_volume": pl.Float64(),
    "bid_volume": pl.Float64(),
    "ask_volume": pl.Float64(),
    "aggressor_side": pl.Utf8(),  # "buy" | "sell" | null
}

BAR_SCHEMA: Final[dict[str, pl.DataType]] = {
    "time": pl.Datetime("us", "UTC"),
    "symbol": pl.Utf8(),
    "timeframe": pl.Utf8(),
    "open": pl.Float64(),
    "high": pl.Float64(),
    "low": pl.Float64(),
    "close": pl.Float64(),
    "volume": pl.Float64(),
    "tick_count": pl.Int64(),
    "buy_volume": pl.Float64(),
    "sell_volume": pl.Float64(),
    "vwap": pl.Float64(),
}
