"""Tests for `tickforge.logging`."""

from __future__ import annotations

import json

import pytest
import structlog

from tickforge.config import LogLevel, get_settings
from tickforge.logging import configure_logging, get_logger


@pytest.fixture(autouse=True)
def _reset_structlog() -> None:
    """Each test gets a fresh structlog config so they don't bleed state."""
    structlog.reset_defaults()


def test_configure_logging_with_explicit_level_emits_at_or_above(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LogLevel.INFO, force_json=True)
    log = get_logger("test")

    log.debug("debug-message")
    log.info("info-message", key="value")

    err = capsys.readouterr().err
    # debug must be filtered out at INFO
    assert "debug-message" not in err
    # info must come through, JSON-encoded
    payloads = [json.loads(line) for line in err.strip().splitlines() if line]
    assert any(p.get("event") == "info-message" and p.get("key") == "value" for p in payloads)


def test_configure_logging_json_output_includes_timestamp_and_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LogLevel.INFO, force_json=True)
    log = get_logger("test")
    log.warning("hello")

    payload = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert payload["event"] == "hello"
    assert payload["level"] == "warning"
    assert "timestamp" in payload


def test_configure_logging_accepts_level_string() -> None:
    # Should not raise.
    configure_logging("DEBUG", force_json=True)


def test_configure_logging_falls_back_to_settings_when_level_omitted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    get_settings.cache_clear()
    try:
        configure_logging(force_json=True)
        log = get_logger("test")
        log.info("filtered-out")  # below WARNING — must not be emitted
        log.warning("kept")
        err = capsys.readouterr().err
        assert "filtered-out" not in err
        assert "kept" in err
    finally:
        get_settings.cache_clear()


def test_get_logger_returns_bound_logger() -> None:
    configure_logging(LogLevel.INFO, force_json=True)
    log = get_logger("mymodule")
    # structlog filtering bound loggers expose .bind / .info etc.
    assert hasattr(log, "bind")
    assert hasattr(log, "info")


def test_human_renderer_used_for_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """When stderr is a TTY (force_json=False), the dev console renderer kicks in."""
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    configure_logging(LogLevel.INFO)  # force_json=None → auto
    log = get_logger("test")
    # Smoke-test: should not raise.
    log.info("readable")
