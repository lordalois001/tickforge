"""Domain exceptions.

Per CLAUDE.md → Code-Conventions → Fehlerbehandlung: layer boundaries translate
foreign exceptions into these. Callers should not need to catch raw DB driver
errors, parquet errors, or transport errors — they should get one of these.
"""

from __future__ import annotations

__all__ = [
    "DataSourceError",
    "IngestionError",
    "OptimizerError",
    "OptimizerResumeError",
    "StrategyContractError",
    "SymbolNotFoundError",
    "TradeViewError",
]


class TradeViewError(Exception):
    """Base for all tradeview-domain exceptions. Don't raise directly."""


class DataSourceError(TradeViewError):
    """A DataSource implementation could not deliver the requested data.

    Wraps transport/format-level failures (parquet read errors, network
    errors, malformed CSV rows, etc.) so callers don't bind to driver
    specifics.
    """


class IngestionError(TradeViewError):
    """An ingestion run could not complete.

    Used for pipeline-level failures: OHLC sanity violations, DB write
    errors translated from asyncpg, gap-detection hard failures (if ever
    configured as fatal).
    """


class SymbolNotFoundError(TradeViewError):
    """A canonical symbol does not exist in the `symbols` table.

    The message must be action-guiding: it shows the exact
    `tradeview symbols add` invocation with any inferred arguments so the
    user can copy-paste it.
    """

    def __init__(
        self,
        symbol: str,
        *,
        asset_class_hint: str | None = None,
        source_hint: str | None = None,
    ) -> None:
        self.symbol = symbol
        self.asset_class_hint = asset_class_hint
        self.source_hint = source_hint

        # Build a runnable command. Required flags get a placeholder the user
        # has to fill; inferred ones get a concrete suggestion. Symbol stays on
        # the first line so a quick `grep "symbols add"` matches.
        head = f"tradeview symbols add {symbol}"
        flags = [
            f"--asset-class {asset_class_hint}"
            if asset_class_hint
            else "--asset-class <future|forex|equity|crypto|index>",
            "--tick-size <e.g. 0.25>",
            "--tick-value <e.g. 12.50>",
        ]
        cmd = head + " \\\n    " + " \\\n    ".join(flags)
        if source_hint:
            cmd += f"\n\n# requested by source: {source_hint}"

        super().__init__(
            f"Symbol '{symbol}' is not registered. Create it first with:\n\n    {cmd}\n"
        )


class StrategyContractError(TradeViewError):
    """A `Strategy` subclass does not satisfy the engine contract.

    Raised by `Strategy.__init_subclass__` when the subclass is structurally
    incompatible with how the engine and optimizer instantiate strategies.
    Catching this at class-definition time produces a clear actionable error
    instead of a confusing TypeError deep inside `OptimizerRunner` when a
    trial tries to spawn the strategy with a params-dict.
    """


class OptimizerError(TradeViewError):
    """Base for optimizer-runtime errors. Don't raise directly."""


class OptimizerResumeError(OptimizerError):
    """An attempt to resume an existing `optimizer_runs` row failed because
    the on-disk environment no longer matches what produced its trials.

    Most commonly: the target strategy's `Strategy.version` was bumped, which
    invalidates every cached trial under the old key. Continuing the run would
    silently mix incompatible result rows, so the resume is hard-failed and
    the user gets a message naming the exact version drift.
    """
