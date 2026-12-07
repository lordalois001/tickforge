"""Tests for `tickforge.exceptions`."""

from __future__ import annotations

import pytest

from tickforge.exceptions import (
    DataSourceError,
    IngestionError,
    OptimizerError,
    OptimizerResumeError,
    StrategyContractError,
    SymbolNotFoundError,
    TickForgeError,
)


def test_all_exceptions_share_base() -> None:
    assert issubclass(DataSourceError, TickForgeError)
    assert issubclass(IngestionError, TickForgeError)
    assert issubclass(SymbolNotFoundError, TickForgeError)


def test_symbol_not_found_message_shows_actionable_command() -> None:
    err = SymbolNotFoundError("NQ_100")
    msg = str(err)
    # Must contain the canonical name, the command to run, and placeholders
    # for the required flags so the user can copy-paste.
    assert "NQ_100" in msg
    assert "tickforge symbols add NQ_100" in msg
    assert "--asset-class" in msg
    assert "--tick-size" in msg
    assert "--tick-value" in msg


def test_symbol_not_found_uses_asset_class_hint_when_provided() -> None:
    err = SymbolNotFoundError("EUR_USD", asset_class_hint="forex")
    msg = str(err)
    # Hint must materialize as a concrete --asset-class flag value, not the
    # placeholder.
    assert "--asset-class forex" in msg
    assert "<future|forex|equity|crypto|index>" not in msg


def test_symbol_not_found_shows_source_hint_as_comment() -> None:
    err = SymbolNotFoundError("ES", source_hint="dukascopy")
    msg = str(err)
    assert "# requested by source: dukascopy" in msg


def test_symbol_not_found_stores_attributes_for_caller_inspection() -> None:
    err = SymbolNotFoundError("BTC_USD", asset_class_hint="crypto", source_hint="csv")
    assert err.symbol == "BTC_USD"
    assert err.asset_class_hint == "crypto"
    assert err.source_hint == "csv"


def test_can_be_raised_and_caught_as_base() -> None:
    with pytest.raises(TickForgeError):
        raise IngestionError("oops")
    with pytest.raises(TickForgeError):
        raise DataSourceError("oops")


def test_strategy_contract_error_is_tickforge_error() -> None:
    assert issubclass(StrategyContractError, TickForgeError)
    with pytest.raises(TickForgeError):
        raise StrategyContractError("bad strategy")


def test_optimizer_resume_error_is_optimizer_error() -> None:
    assert issubclass(OptimizerResumeError, OptimizerError)
    assert issubclass(OptimizerError, TickForgeError)
    with pytest.raises(OptimizerError):
        raise OptimizerResumeError(
            "Strategy MyStrategy version changed from 0.1.0 to 0.2.0 since last run."
        )
