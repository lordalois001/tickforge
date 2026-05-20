"""Time-axis that renders human-readable timestamps instead of Unix epochs.

Pyqtgraph's default `AxisItem.tickStrings` formats the tick value as a
plain float. For OHLC charts whose x is seconds-since-epoch that means
labels like `1.708e+09` — illegible. `DateTimeAxisItem` overrides
`tickStrings` to convert tick values back to UTC datetimes and
formats them at one of four zoom levels:

| visible span        | format                |
|---------------------|-----------------------|
| > 90 days           | `Jan 2024`            |
| 7 - 90 days         | `Jan 15`              |
| 1 - 7 days          | `Jan 15 14:00`        |
| < 1 day             | `14:30`               |

UTC is non-negotiable for Phase 4 to stay consistent with `bars_1s.time`
(TIMESTAMPTZ UTC). Local-time display is a Settings option in a later
phase — by then we have a Settings dialog to host the toggle.

The format breakpoints derive from `spacing` (the gap between two
consecutive ticks pyqtgraph hands us in seconds), not from a manually
computed visible-range, so the formatter follows zoom automatically.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pyqtgraph as pg

__all__ = ["DateTimeAxisItem", "format_tick_for_spacing"]


SECONDS_PER_DAY = 86_400.0

# Hardcoded English month abbreviations — `strftime("%b")` honours the
# user's LC_TIME locale, which produces "März"/"avr."/"янв." on
# non-English systems. The product convention (per CLAUDE.md UTC rule)
# is one canonical English representation everywhere; localisation is
# a Settings-phase concern.
_MONTH_ABBR: tuple[str, ...] = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)  # fmt: skip


def format_tick_for_spacing(value: float, spacing: float) -> str:
    """Format `value` (seconds-since-epoch) at the granularity implied
    by `spacing` (seconds between ticks).

    Pure function so it's easy to test without spinning up a Qt scene.
    Always English month names — see `_MONTH_ABBR` for the rationale.
    """
    try:
        dt = datetime.fromtimestamp(value, tz=UTC)
    except (OverflowError, ValueError, OSError):
        # Far-future / far-past values that overflow the platform's
        # time_t. Fall back to the raw number.
        return f"{value:.0f}"
    mon = _MONTH_ABBR[dt.month - 1]
    if spacing >= 90 * SECONDS_PER_DAY:
        return f"{mon} {dt.year}"
    if spacing >= 1 * SECONDS_PER_DAY:
        return f"{mon} {dt.day:02d}"
    if spacing >= 3600.0:  # 1 hour
        return f"{mon} {dt.day:02d} {dt.hour:02d}:{dt.minute:02d}"
    return f"{dt.hour:02d}:{dt.minute:02d}"


class DateTimeAxisItem(pg.AxisItem):  # type: ignore[misc]
    """Bottom-axis replacement for charts whose x is UTC seconds."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)

    def tickStrings(  # noqa: N802 — Qt API
        self, values: list[float], scale: float, spacing: float
    ) -> list[str]:
        # `scale` is the unit multiplier from data → display; we
        # always work in seconds so it should be 1.0, but multiply
        # defensively to honour the AxisItem contract.
        return [format_tick_for_spacing(float(v) * float(scale), spacing) for v in values]
