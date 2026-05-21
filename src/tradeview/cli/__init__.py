"""Top-level Click CLI for TradeView.

Single entry point `tradeview` with subgroups:

* `tradeview symbols` — register and inspect canonical symbols.
* `tradeview ingest` — pull tick data from a source into `bars_1s`.
* `tradeview bars`   — inspect bars in storage.
* `tradeview gui`    — launch the desktop GUI.

(Future: `tradeview train`, `tradeview backtest`.)

Per CLAUDE.md → Architektur-Invarianten → CLI-Konventionen, output goes
through structlog (human-readable in a TTY, JSON when piped) and commands
are idempotent unless they ask for `--force`.
"""

from __future__ import annotations

from pathlib import Path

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


# `gui` is lazy-imported so the click group can still be built when
# PySide6 / pyqtgraph aren't installed (head-less server install) and
# so the pre-commit mypy hook — which doesn't bundle PySide6 stubs —
# doesn't have to chase imports through the entire GUI tree.
@main.command("gui", context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--strategies-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=(
        "Directory to scan for Strategy subclasses. Defaults to the repo's "
        "`strategies/` directory. Pass an empty string to disable discovery."
    ),
)
def _gui(strategies_dir: Path | None) -> None:
    """Launch the TradeView GUI."""
    # Lazy import: see the comment above the decorator.
    from tradeview.cli.gui import run_gui  # noqa: PLC0415

    run_gui(strategies_dir=strategies_dir)
