"""`tickforge ingest` — pull tick data into `bars_1s`.

Subcommands:

* `dukascopy` — read parquet files from a Dukascopy-shaped directory.
* `csv` — read a tick CSV (MT5tick or generic_tick).

Both share the same conflict-policy options: idempotent by default,
`--replace` flips to per-row UPDATE.

Date parsing accepts plain ISO dates (interpreted as UTC midnight) or full
ISO datetimes with offset.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import click

from tickforge.data.futures_import import import_futures
from tickforge.data.ingestion import IngestionPipeline
from tickforge.data.sources.csv import CSVSource
from tickforge.data.sources.dukascopy import DukascopyParquetSource
from tickforge.exceptions import IngestionError, SymbolNotFoundError
from tickforge.logging import get_logger

__all__ = ["ingest"]

_log = get_logger(__name__)


def _parse_when(value: str) -> datetime:
    """Accept either ``YYYY-MM-DD`` (→ UTC midnight) or any ISO datetime."""
    try:
        d = date.fromisoformat(value)
        return datetime(d.year, d.month, d.day, tzinfo=UTC)
    except ValueError:
        pass
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@click.group()
def ingest() -> None:
    """Ingest tick data from a source into the 1s bars table."""


# ─── shared options ──────────────────────────────────────────────────────────


def _common_options[F: Callable[..., None]](fn: F) -> F:
    fn = click.option("--symbol", required=True, help="Canonical symbol, e.g. NQ_100.")(fn)
    fn = click.option(
        "--since",
        required=True,
        callback=lambda _ctx, _p, v: _parse_when(v),
        help="Inclusive start (YYYY-MM-DD or ISO datetime, UTC).",
    )(fn)
    fn = click.option(
        "--until",
        required=True,
        callback=lambda _ctx, _p, v: _parse_when(v),
        help="Exclusive end (YYYY-MM-DD or ISO datetime, UTC).",
    )(fn)
    fn = click.option(
        "--replace",
        is_flag=True,
        help="Per-row UPDATE on conflict instead of the default DO NOTHING.",
    )(fn)
    fn = click.option(
        "--gap-threshold",
        type=int,
        default=10,
        show_default=True,
        help="Log gaps between bars longer than this many seconds.",
    )(fn)
    return fn


# ─── dukascopy ───────────────────────────────────────────────────────────────


@ingest.command("dukascopy")
@_common_options
@click.option(
    "--path",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    required=True,
    help="Root directory containing <SYMBOL>/YYYY-MM-DD.parquet files "
    "(or the symbol directory itself).",
)
def ingest_dukascopy(
    symbol: str,
    since: datetime,
    until: datetime,
    replace: bool,
    gap_threshold: int,
    path: Path,
) -> None:
    """Ingest Dukascopy parquet ticks."""
    source = DukascopyParquetSource(path)
    _run_ingest(source, symbol, since, until, replace, gap_threshold)


# ─── csv ─────────────────────────────────────────────────────────────────────


@ingest.command("csv")
@_common_options
@click.option(
    "--file",
    "file_",
    type=click.Path(exists=True, dir_okay=False, file_okay=True, path_type=Path),
    required=True,
    help="Path to the tick CSV.",
)
@click.option(
    "--schema",
    type=click.Choice(["mt5tick", "generic_tick"], case_sensitive=False),
    default=None,
    help="Skip header auto-detection and use this schema.",
)
def ingest_csv(
    symbol: str,
    since: datetime,
    until: datetime,
    replace: bool,
    gap_threshold: int,
    file_: Path,
    schema: str | None,
) -> None:
    """Ingest a tick CSV."""
    source = CSVSource(file_, schema=schema)  # type: ignore[arg-type]
    _run_ingest(source, symbol, since, until, replace, gap_threshold)


# ─── futures minute CSVs ─────────────────────────────────────────────────────


@ingest.command("futures")
@click.option(
    "--dir",
    "directory",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    required=True,
    help="Folder with <CONTRACT>_1min.csv files.",
)
def ingest_futures(directory: Path) -> None:
    """Import futures minute CSVs as one continuous series per market."""
    for symbol, (inserted, skipped) in asyncio.run(import_futures(directory)).items():
        click.echo(f"{symbol}: {inserted} bars inserted, {skipped} already present.")


# ─── shared runner ───────────────────────────────────────────────────────────


def _run_ingest(
    source: object,
    symbol: str,
    since: datetime,
    until: datetime,
    replace: bool,
    gap_threshold: int,
) -> None:
    pipeline = IngestionPipeline(replace=replace, gap_threshold_seconds=gap_threshold)
    try:
        stats = asyncio.run(pipeline.ingest(source, symbol, since, until))  # type: ignore[arg-type]
    except SymbolNotFoundError as err:
        click.echo(str(err), err=True)
        sys.exit(2)
    except IngestionError as err:
        click.echo(f"Ingestion failed: {err}", err=True)
        sys.exit(1)

    click.echo(
        f"Ingested {stats.bars_inserted} bars "
        f"({stats.bars_skipped} skipped, "
        f"{stats.gaps_detected} gap(s), "
        f"from {stats.ticks_read} ticks)."
    )
