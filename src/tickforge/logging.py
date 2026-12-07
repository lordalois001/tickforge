"""Logging setup.

Per CLAUDE.md → Architektur-Invarianten → Datentypen & Transport:
`structlog` is the only logger. Human-readable in a TTY (with colors),
JSON-Lines otherwise (pipes, files, log shippers).

Use `configure_logging()` once at process entry (CLI, GUI bootstrap, test
harness), then `get_logger(__name__)` everywhere else.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from tickforge.config import LogLevel, get_settings

__all__ = ["configure_logging", "get_logger"]


def configure_logging(
    level: LogLevel | str | None = None,
    *,
    force_json: bool | None = None,
) -> None:
    """Configure structlog + stdlib logging.

    Args:
        level: Log level. If None, falls back to `Settings.log_level`.
        force_json: Force JSON output regardless of TTY detection. None = auto.
    """
    if level is None:
        level = get_settings().log_level
    if isinstance(level, str):
        level = LogLevel(level.upper())

    json_output = force_json if force_json is not None else not sys.stderr.isatty()

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    renderer: Any
    renderer = (
        structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level.value)),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a bound logger. `name` is conventionally `__name__`."""
    return structlog.get_logger(name)  # type: ignore[no-any-return]
