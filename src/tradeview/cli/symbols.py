"""`tradeview symbols` — manage the canonical `symbols` table.

Subcommands:

* `add` — register a new canonical symbol. Required: name, asset class,
  tick size, tick value. Idempotent: if the symbol already exists the
  command is a no-op unless `--force` is set, in which case the metadata
  is updated.
* `list` — print the registered symbols as a table (human) or JSON Lines
  (when piped).
"""

from __future__ import annotations

import asyncio
import json
import sys

import asyncpg
import click

from tradeview.config import get_settings
from tradeview.data.types import AssetClass
from tradeview.logging import get_logger

__all__ = ["symbols"]

_log = get_logger(__name__)


@click.group()
def symbols() -> None:
    """Manage canonical symbols (`symbols` table)."""


@symbols.command("add")
@click.argument("symbol")
@click.option(
    "--asset-class",
    type=click.Choice([ac.value for ac in AssetClass], case_sensitive=False),
    required=True,
    help="Asset class (future, forex, equity, crypto, index).",
)
@click.option(
    "--tick-size",
    type=float,
    required=True,
    help="Minimum price increment (e.g. 0.25 for ES, 0.00001 for EUR_USD).",
)
@click.option(
    "--tick-value",
    type=float,
    required=True,
    help="Currency value of one tick (e.g. 12.50 for ES).",
)
@click.option(
    "--currency",
    default="USD",
    show_default=True,
    help="Quote currency.",
)
@click.option(
    "--description",
    default=None,
    help="Optional human-readable description.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Update the row if it already exists. Without this flag, a "
    "pre-existing symbol is a no-op.",
)
def symbols_add(
    symbol: str,
    asset_class: str,
    tick_size: float,
    tick_value: float,
    currency: str,
    description: str | None,
    force: bool,
) -> None:
    """Register canonical SYMBOL (e.g. NQ_100, ES, EUR_USD)."""
    asyncio.run(
        _add_symbol(
            symbol=symbol,
            asset_class=asset_class.lower(),
            tick_size=tick_size,
            tick_value=tick_value,
            currency=currency,
            description=description,
            force=force,
        )
    )


@symbols.command("list")
def symbols_list() -> None:
    """List all registered symbols."""
    rows = asyncio.run(_list_symbols())
    if not sys.stdout.isatty():
        for r in rows:
            click.echo(json.dumps(r, default=str))
        return
    if not rows:
        click.echo("(no symbols registered)")
        return
    click.echo(f"{'SYMBOL':<12} {'CLASS':<8} {'TICK_SIZE':>12} {'TICK_VALUE':>12} {'CCY':<4}")
    for r in rows:
        # Cast tick_size/value through str: asyncpg returns Decimal for NUMERIC
        # columns and mypy --strict refuses to assume Decimal supports float().
        sym = str(r["symbol"])
        cls = str(r["asset_class"])
        size = float(str(r["tick_size"]))
        value = float(str(r["tick_value"]))
        ccy = str(r["currency"])
        click.echo(f"{sym:<12} {cls:<8} {size:>12g} {value:>12g} {ccy:<4}")


# ─── internals ───────────────────────────────────────────────────────────────


async def _add_symbol(
    *,
    symbol: str,
    asset_class: str,
    tick_size: float,
    tick_value: float,
    currency: str,
    description: str | None,
    force: bool,
) -> None:
    dsn = get_settings().database.dsn
    conn = await asyncpg.connect(dsn=dsn)
    try:
        existing = await conn.fetchrow("SELECT id FROM symbols WHERE symbol = $1", symbol)
        if existing and not force:
            _log.info("symbols.add.exists", symbol=symbol)
            click.echo(f"Symbol {symbol!r} already registered (use --force to update).")
            return
        if existing and force:
            await conn.execute(
                "UPDATE symbols SET asset_class=$2, tick_size=$3, tick_value=$4, "
                "currency=$5, description=$6, updated_at=now() WHERE symbol=$1",
                symbol,
                asset_class,
                tick_size,
                tick_value,
                currency,
                description,
            )
            _log.info("symbols.add.updated", symbol=symbol)
            click.echo(f"Symbol {symbol!r} updated.")
            return
        await conn.execute(
            "INSERT INTO symbols (symbol, asset_class, tick_size, tick_value, "
            "currency, description) VALUES ($1, $2, $3, $4, $5, $6)",
            symbol,
            asset_class,
            tick_size,
            tick_value,
            currency,
            description,
        )
        _log.info("symbols.add.created", symbol=symbol)
        click.echo(f"Symbol {symbol!r} created.")
    finally:
        await conn.close()


async def _list_symbols() -> list[dict[str, object]]:
    dsn = get_settings().database.dsn
    conn = await asyncpg.connect(dsn=dsn)
    try:
        rows = await conn.fetch(
            "SELECT symbol, asset_class, tick_size, tick_value, currency, description "
            "FROM symbols ORDER BY symbol"
        )
        return [dict(r) for r in rows]
    finally:
        await conn.close()
