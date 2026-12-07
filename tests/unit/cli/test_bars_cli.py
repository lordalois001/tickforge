"""Smoke tests for `tickforge bars`."""

from __future__ import annotations

from click.testing import CliRunner

from tickforge.cli import main


def test_bars_group_lists_head_subcommand() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["bars", "--help"])
    assert result.exit_code == 0
    assert "head" in result.output


def test_bars_head_help_shows_required_options() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["bars", "head", "--help"])
    assert result.exit_code == 0
    assert "--symbol" in result.output
    assert "--timeframe" in result.output
    assert "--limit" in result.output


def test_bars_head_rejects_invalid_timeframe() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["bars", "head", "--symbol", "ES", "--timeframe", "2m"])
    assert result.exit_code != 0
    assert "Invalid value" in result.output


def test_main_help_lists_bars_group() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "bars" in result.output
