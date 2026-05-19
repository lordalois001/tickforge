"""Top-level Click CLI for TradeView.

Single entry point `tradeview` with subgroups:

* `tradeview symbols` — register and inspect canonical symbols.
* `tradeview ingest` — pull tick data from a source into `bars_1s`.

(Future: `tradeview gui`, `tradeview train`, `tradeview backtest`.)

Per CLAUDE.md → Architektur-Invarianten → CLI-Konventionen, output goes
through structlog (human-readable in a TTY, JSON when piped) and commands
are idempotent unless they ask for `--force`.
"""

from __future__ import annotations

import click

from tradeview import __version__
from tradeview.cli.bars import bars
from tradeview.cli.ingest import ingest
from tradeview.cli.symbols import symbols
from tradeview.logging import configure_logging

__all__ = ["main"]


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="tradeview")
@click.option(
    "--log-level",
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"], case_sensitive=False),
    default=None,
    help="Override the log level for this invocation.",
)
def main(log_level: str | None) -> None:
    """TradeView — Python TradingView clone."""
    configure_logging(level=log_level)


main.add_command(symbols)
main.add_command(ingest)
main.add_command(bars)
