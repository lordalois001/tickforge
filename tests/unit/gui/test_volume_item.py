"""Tests for `VolumeItem` and `format_volume_compact`.

The compact-number formatter is pure logic and gets the strict tests;
the graphics item is smoke-tested (instantiate, set_data, bounding
rect tracks the data range).
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from tradeview.gui.chart.volume_item import VolumeItem, format_volume_compact

# ─── compact formatter ─────────────────────────────────────────────────────


def test_format_compact_handles_thousands() -> None:
    assert format_volume_compact(47_500) == "47.5K"
    assert format_volume_compact(1_000) == "1.0K"
    assert format_volume_compact(999) == "999"
    assert format_volume_compact(0) == "0"


def test_format_compact_handles_millions() -> None:
    assert format_volume_compact(1_200_000) == "1.2M"
    assert format_volume_compact(15_500_000) == "15.5M"


def test_format_compact_handles_non_finite() -> None:
    assert format_volume_compact(float("nan")) == ""
    assert format_volume_compact(float("inf")) == ""


def test_format_compact_handles_negative() -> None:
    # Volume should never be negative, but the formatter mustn't blow
    # up on one if it ever sneaks through.
    assert format_volume_compact(-1_500) == "-1.5K"


# ─── VolumeItem smoke ──────────────────────────────────────────────────────


def test_volume_item_empty_data_yields_zero_bounds(qapp: QApplication) -> None:
    item = VolumeItem()
    empty = np.array([], dtype=float)
    item.set_data(empty, empty, empty, empty)
    rect = item.boundingRect()
    assert rect.width() == 0
    assert rect.height() == 0


def test_volume_item_set_data_grows_bounds(qapp: QApplication) -> None:
    item = VolumeItem()
    x = np.arange(20, dtype=float)
    opens = np.full(20, 100.0)
    closes = opens + np.array([0.5 if i % 2 == 0 else -0.5 for i in range(20)])
    volumes = (np.sin(x / 3) ** 2) * 5000 + 100
    item.set_data(x, opens, closes, volumes)
    rect = item.boundingRect()
    assert rect.width() > 0
    assert rect.height() > 0
    # Y bottom is exactly 0 (volume rests on the X axis); top is
    # roughly the max volume.
    assert math.isclose(rect.top(), 0.0, abs_tol=1e-9)
    assert rect.bottom() >= float(volumes.max()) * 0.99


def test_volume_item_rejects_array_length_mismatch(qapp: QApplication) -> None:
    item = VolumeItem()
    x = np.arange(5, dtype=float)
    bad = np.arange(4, dtype=float)
    ok = np.arange(5, dtype=float)
    with pytest.raises(ValueError, match="length mismatch"):
        item.set_data(x, bad, ok, ok)


def test_volume_item_body_width_ratio_validation(qapp: QApplication) -> None:
    with pytest.raises(ValueError, match="body_width_ratio"):
        VolumeItem(body_width_ratio=0.0)
    with pytest.raises(ValueError, match="body_width_ratio"):
        VolumeItem(body_width_ratio=1.5)
