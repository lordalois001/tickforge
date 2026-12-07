"""EquityCurvePane + OscillatorPane — replay-cursor-aware sub-panes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tickforge.gui.panes.equity_curve_pane import EquityCurvePane
from tickforge.gui.panes.oscillator_pane import OscillatorPane


def _times(n: int) -> list[datetime]:
    base = datetime(2024, 1, 1, 9, 30, tzinfo=UTC)
    return [base + timedelta(seconds=i) for i in range(n)]


# ─── EquityCurvePane ──────────────────────────────────────────────────────


def test_equity_pane_no_data_renders_nothing(qapp: object) -> None:
    pane = EquityCurvePane()
    pane.set_full_curve([], [])
    pane.set_visible_idx(0)
    assert pane.total_points == 0


def test_equity_pane_set_full_curve_then_visible_idx(qapp: object) -> None:
    pane = EquityCurvePane()
    pane.set_full_curve(_times(100), list(range(100_000, 100_100)))
    assert pane.total_points == 100

    pane.set_visible_idx(0)
    pane.set_visible_idx(50)
    pane.set_visible_idx(99)
    pane.set_visible_idx(99999)  # clamps without raising


def test_equity_pane_length_mismatch_raises(qapp: object) -> None:
    pane = EquityCurvePane()
    with pytest.raises(ValueError, match="length mismatch"):
        pane.set_full_curve(_times(5), [1.0, 2.0, 3.0])


def test_equity_pane_clear(qapp: object) -> None:
    pane = EquityCurvePane()
    pane.set_full_curve(_times(10), [100.0] * 10)
    pane.clear_curve()
    assert pane.total_points == 0


# ─── OscillatorPane ──────────────────────────────────────────────────────


def test_oscillator_pane_starts_empty(qapp: object) -> None:
    pane = OscillatorPane()
    assert pane.series_ids == []


def test_oscillator_pane_set_series_creates_lines(qapp: object) -> None:
    pane = OscillatorPane()
    pane.set_series(
        x_times=_times(20),
        series_by_id={
            "rsi(period=14)@1m": [None, None, None] + [50.0] * 17,
            "macd(fast=12,slow=26)@1m": [0.0] * 20,
        },
    )
    assert sorted(pane.series_ids) == [
        "macd(fast=12,slow=26)@1m",
        "rsi(period=14)@1m",
    ]


def test_oscillator_pane_replaces_series_removes_stale(qapp: object) -> None:
    pane = OscillatorPane()
    pane.set_series(
        x_times=_times(10),
        series_by_id={"a": [1.0] * 10, "b": [2.0] * 10},
    )
    pane.set_series(
        x_times=_times(10),
        series_by_id={"b": [3.0] * 10, "c": [4.0] * 10},
    )
    assert sorted(pane.series_ids) == ["b", "c"]


def test_oscillator_pane_visible_idx_handles_none_gaps(qapp: object) -> None:
    pane = OscillatorPane()
    pane.set_series(
        x_times=_times(10),
        series_by_id={"rsi": [None] * 5 + [50.0, 55.0, 60.0, 65.0, 70.0]},
    )
    # No crash on the all-None prefix.
    pane.set_visible_idx(3)
    # Then with real data visible.
    pane.set_visible_idx(9)


def test_oscillator_pane_clear(qapp: object) -> None:
    pane = OscillatorPane()
    pane.set_series(x_times=_times(5), series_by_id={"x": [1.0] * 5})
    pane.clear_series()
    assert pane.series_ids == []


if __name__ == "__main__":
    pytest.main([__file__])
