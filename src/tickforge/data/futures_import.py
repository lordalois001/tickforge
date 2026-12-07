"""Import per-contract futures minute CSVs as one continuous series per market.

Input files are named ``<ROOT><MONTH><YEARDIGIT>_1min.csv`` (``MNQH6_1min.csv``)
with the columns ``window_start`` (ns since epoch), ``open``, ``high``, ``low``,
``close``, ``volume``, ``transactions``, ``dollar_volume``,
``session_end_date``.

The files hold minute bars. Each one is stored as a single row in ``bars_1s``
at the start of its minute, so intraminute order of stop and target is unknown.

Roll rule: a session trades the contract that had the most volume in the
previous session (so no future knowledge is used) and never rolls back to an
earlier expiry. Prices are not back-adjusted; expect a jump at each roll.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from tickforge.data.ingestion import IngestionPipeline
from tickforge.data.storage._pool import create_pool
from tickforge.logging import get_logger

__all__ = ["MARKETS", "Market", "front_month_bars", "import_futures", "read_contracts"]

_log = get_logger(__name__)

_FILE_RE = re.compile(r"^(?P<root>[A-Z]+)(?P<month>[FGHJKMNQUVXZ])(?P<year>\d)_1min\.csv$")
_MONTHS = "FGHJKMNQUVXZ"


@dataclass(frozen=True, slots=True)
class Market:
    tick_size: float
    tick_value: float
    description: str


MARKETS: dict[str, Market] = {
    "MNQ": Market(0.25, 0.5, "Micro E-mini Nasdaq-100"),
    "MES": Market(0.25, 1.25, "Micro E-mini S&P 500"),
    "GC": Market(0.1, 10.0, "Gold"),
    "SI": Market(0.005, 25.0, "Silver"),
    "HG": Market(0.0005, 12.5, "Copper"),
    "BTC": Market(5.0, 25.0, "Bitcoin"),
    "MBT": Market(5.0, 0.5, "Micro Bitcoin"),
}


def read_contracts(directory: Path, root: str) -> pl.DataFrame:
    """All contract files of one market, tagged with a sortable expiry."""
    frames = []
    for path in sorted(directory.glob(f"{root}*_1min.csv")):
        match = _FILE_RE.match(path.name)
        if match is None or match["root"] != root:
            continue
        expiry = (2020 + int(match["year"])) * 100 + _MONTHS.index(match["month"]) + 1
        frame = pl.read_csv(
            path,
            columns=[
                "window_start",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "transactions",
                "dollar_volume",
                "session_end_date",
            ],
            schema_overrides={
                "window_start": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Float64,
                "transactions": pl.Int64,
                "dollar_volume": pl.Float64,
                "session_end_date": pl.String,
            },
        )
        if frame.height:
            frames.append(frame.with_columns(pl.lit(expiry).alias("expiry")))
    return pl.concat(frames) if frames else pl.DataFrame()


def front_month_bars(contracts: pl.DataFrame, symbol: str) -> pl.DataFrame:
    """Reduce all contracts of a market to one continuous bar series."""
    leaders = (
        contracts.group_by("session_end_date", "expiry")
        .agg(pl.col("volume").sum())
        .sort(["session_end_date", "volume"], descending=[False, True])
        .group_by("session_end_date", maintain_order=True)
        .first()
    )
    chosen: list[int] = []
    current = 0
    previous_leader: int | None = None
    for leader in leaders["expiry"].to_list():
        # Yesterday's leader decides today; the very first session has none.
        current = max(current, leader if previous_leader is None else previous_leader)
        chosen.append(current)
        previous_leader = leader
    schedule = leaders.select("session_end_date").with_columns(pl.Series("expiry", chosen))
    return (
        contracts.join(schedule, on=["session_end_date", "expiry"], how="inner")
        .unique(subset=["window_start"], keep="first", maintain_order=True)
        .sort("window_start")
        .select(
            pl.from_epoch("window_start", time_unit="ns")
            .dt.cast_time_unit("us")
            .dt.replace_time_zone("UTC")
            .alias("time"),
            pl.lit(symbol).alias("symbol"),
            "open",
            "high",
            "low",
            "close",
            "volume",
            pl.col("transactions").alias("tick_count"),
            pl.lit(None, dtype=pl.Float64).alias("buy_volume"),
            pl.lit(None, dtype=pl.Float64).alias("sell_volume"),
            pl.when(pl.col("volume") > 0)
            .then(pl.col("dollar_volume") / pl.col("volume"))
            .alias("vwap"),
        )
    )


async def import_futures(directory: Path) -> dict[str, tuple[int, int]]:
    """Register the markets and load their bars.

    Returns ``{symbol: (inserted, skipped)}``. Idempotent: rows that already
    exist are left untouched.
    """
    pipeline = IngestionPipeline()
    pool = await create_pool(min_size=1, max_size=2, numeric_as_float=False)
    results: dict[str, tuple[int, int]] = {}
    try:
        async with pool.acquire() as conn:
            for symbol, market in MARKETS.items():
                contracts = read_contracts(directory, symbol)
                if contracts.height == 0:
                    continue
                bars = front_month_bars(contracts, symbol)
                await conn.execute(
                    "INSERT INTO symbols (symbol, asset_class, tick_size, tick_value, "
                    "currency, description) VALUES ($1, 'future', $2, $3, 'USD', $4) "
                    "ON CONFLICT (symbol) DO NOTHING",
                    symbol,
                    market.tick_size,
                    market.tick_value,
                    market.description,
                )
                symbol_id = await conn.fetchval("SELECT id FROM symbols WHERE symbol = $1", symbol)
                inserted = skipped = 0
                for chunk in bars.iter_slices(100_000):
                    done, left = await pipeline._write_bars(conn, chunk, symbol_id)
                    inserted, skipped = inserted + done, skipped + left
                results[symbol] = (inserted, skipped)
                _log.info("futures_import.done", symbol=symbol, inserted=inserted, skipped=skipped)
    finally:
        await pool.close()
    return results
