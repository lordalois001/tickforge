"""Tests for `tradeview.gui.chart.datetime_axis.format_tick_for_spacing`.

The four zoom-level branches are the contract: which `spacing` falls
into which format. Plus the overflow / far-future fallback path.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tradeview.gui.chart.datetime_axis import format_tick_for_spacing

# A reference timestamp we can sanity-check: 2024-03-15 14:30:00 UTC.
_REF = int(datetime(2024, 3, 15, 14, 30, 0, tzinfo=UTC).timestamp())


def test_intraday_spacing_renders_hh_mm() -> None:
    # Spacing < 1 hour → HH:MM only.
    assert format_tick_for_spacing(_REF, spacing=60) == "14:30"
    assert format_tick_for_spacing(_REF, spacing=15) == "14:30"


def test_intraweek_spacing_renders_month_day_hhmm() -> None:
    # Spacing between 1 hour and 1 day → "Mar 15 14:30".
    out = format_tick_for_spacing(_REF, spacing=3600)
    assert out == "Mar 15 14:30"


def test_multiday_spacing_renders_month_day() -> None:
    # Spacing between 1 day and 90 days → "Mar 15".
    assert format_tick_for_spacing(_REF, spacing=86_400) == "Mar 15"
    assert format_tick_for_spacing(_REF, spacing=86_400 * 7) == "Mar 15"


def test_multimonth_spacing_renders_month_year() -> None:
    # Spacing >= 90 days → "Mar 2024".
    assert format_tick_for_spacing(_REF, spacing=86_400 * 90) == "Mar 2024"
    assert format_tick_for_spacing(_REF, spacing=86_400 * 365) == "Mar 2024"


def test_overflowing_value_falls_back_to_number() -> None:
    # Platforms differ on what fromtimestamp() can take; sufficiently
    # extreme values raise OverflowError / ValueError / OSError. The
    # formatter must not raise.
    out = format_tick_for_spacing(1e30, spacing=60)
    assert "e+" in out or "1e30" in out or "1000000" in out  # plain float repr
