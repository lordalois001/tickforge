"""`tickforge bars` — inspect bars in storage.

Currently a single subcommand:

    tickforge bars head --symbol NQ_100 --timeframe 5m --limit 20

Prints the last N bars for a symbol/timeframe. Human-readable table when
stdout is a TTY, JSON Lines otherwise — same convention as
`tickforge symbols list`.
"""

from __future__ import annotations

import asyncio
import json
import sys

import click

from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import Timeframe
from tickforge.exceptions import SymbolNotFoundError

__all__ = ["bars"]


@click.group()
def bars() -> None:
    """Inspect bars in storage."""


@bars.command("head")
@click.option("--symbol", required=True, help="Canonical symbol, e.g. NQ_100.")
@click.option(
    "--timeframe",
    type=click.Choice([tf.value for tf in Timeframe], case_sensitive=False),
    default=Timeframe.S1.value,
    show_default=True,
    help="Timeframe to read (1s, 1m, 5m, 15m).",
)
@click.option(
    "--limit",
    type=int,
    default=20,
    show_default=True,
    help="Number of bars to print (most recent, in chronological order).",
)
def bars_head(symbol: str, timeframe: str, limit: int) -> None:
    """Print the latest LIMIT bars for SYMBOL at TIMEFRAME."""
    try:
        asyncio.run(_print_head(symbol, Timeframe(timeframe), limit))
    except SymbolNotFoundError as err:
        click.echo(str(err), err=True)
        sys.exit(2)


async def _print_head(symbol: str, timeframe: Timeframe, limit: int) -> None:
    async with BarRepository.from_settings() as repo:
        df = await repo.tail(symbol, timeframe, limit=limit)

    if not sys.stdout.isatty():
        for row in df.iter_rows(named=True):
            click.echo(json.dumps(row, default=str))
        return

    if df.height == 0:
        click.echo(f"(no bars for {symbol} {timeframe.value})")
        return

    header = (
        f"{'TIME':<26} {'OPEN':>10} {'HIGH':>10} {'LOW':>10} {'CLOSE':>10} {'VOLUME':>12} {'TC':>6}"
    )
    click.echo(header)
    click.echo("-" * len(header))
    for row in df.iter_rows(named=True):
        time_s = row["time"].isoformat()
        vol = row["volume"]
        vol_s = "—" if vol is None else f"{vol:>12g}"
        tc = row["tick_count"]
        tc_s = "—" if tc is None else f"{tc:>6d}"
        click.echo(
            f"{time_s:<26} {row['open']:>10g} {row['high']:>10g} "
            f"{row['low']:>10g} {row['close']:>10g} {vol_s} {tc_s}"
        )
