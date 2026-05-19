"""Smoke tests for the top-level CLI.

Validates Click wiring without exercising the DB or actual ingestion. The
end-to-end behaviour is covered by the integration test against
TimescaleDB.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from tradeview import __version__
from tradeview.cli import main
from tradeview.cli.ingest import _parse_when


def test_main_has_expected_subcommands() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "symbols" in result.output
    assert "ingest" in result.output


def test_version_flag() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_symbols_group_lists_subcommands() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["symbols", "--help"])
    assert result.exit_code == 0
    assert "add" in result.output
    assert "list" in result.output


def test_ingest_group_lists_subcommands() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["ingest", "--help"])
    assert result.exit_code == 0
    assert "dukascopy" in result.output
    assert "csv" in result.output


def test_ingest_dukascopy_help_shows_options() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["ingest", "dukascopy", "--help"])
    assert result.exit_code == 0
    assert "--symbol" in result.output
    assert "--since" in result.output
    assert "--until" in result.output
    assert "--path" in result.output
    assert "--replace" in result.output


def test_ingest_csv_help_shows_options() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["ingest", "csv", "--help"])
    assert result.exit_code == 0
    assert "--file" in result.output
    assert "--schema" in result.output


def test_symbols_add_help_shows_required_options() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["symbols", "add", "--help"])
    assert result.exit_code == 0
    assert "--asset-class" in result.output
    assert "--tick-size" in result.output
    assert "--tick-value" in result.output


# ─── _parse_when ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2024-05-01", datetime(2024, 5, 1, tzinfo=UTC)),
        ("2024-05-01T10:30:00+00:00", datetime(2024, 5, 1, 10, 30, tzinfo=UTC)),
        ("2024-05-01T10:30:00", datetime(2024, 5, 1, 10, 30, tzinfo=UTC)),  # naive → UTC
    ],
)
def test_parse_when_accepts_date_and_datetime_iso(raw: str, expected: datetime) -> None:
    assert _parse_when(raw) == expected


def test_parse_when_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        _parse_when("not-a-date")
