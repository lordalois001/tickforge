"""V-chart-pan-zoom: validation screenshots for the pan/zoom fix.

Synthesises a 6-month run of M5 NQ_100-style bars (~50k candles) and
renders two screenshots:

1. ``before_full_zoom.png`` — explicitly sets the X view to the full
   data range. Reproduces the pre-fix mess: candles render as sub-1-px
   strips, wicks overlap, no signal-to-noise.
2. ``after_default_zoom.png`` — uses the new default ``set_data``
   behaviour: right-anchored on the last 200 bars. Candles are wide,
   bull/bear colour visible, the chart reads at a glance.

Run:

    uv run python -m tests.integration.validation.chart_pan_zoom
"""

from __future__ import annotations

import math
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import polars as pl
from PySide6.QtCore import QEventLoop, QSize, QTimer
from PySide6.QtWidgets import QApplication

from tradeview.data.types import BAR_SCHEMA, Timeframe
from tradeview.gui.app import bootstrap
from tradeview.gui.panes.chart_pane import ChartPane

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "chart-pan-zoom-screenshots"


def _synth_six_months_m5() -> pl.DataFrame:
    """50k+ M5 bars with realistic intra-bar movement so the
    overlapping-candles bug is structurally stressed."""
    import random  # noqa: PLC0415

    rng = random.Random(42)
    start = datetime(2024, 1, 1, 0, 0, tzinfo=UTC)
    n = int(180 * 24 * (60 / 5))  # 180 days, 5-min bars
    rows = []
    price = 17_000.0  # NQ-ish
    for i in range(n):
        # Random walk + slight upward drift + occasional gap.
        step = rng.gauss(0.0, 3.0) + 0.4 * math.sin(i / 500)
        new_price = max(1.0, price + step)
        op = price
        cl = new_price
        hi = max(op, cl) + abs(rng.gauss(0.0, 2.0))
        lo = min(op, cl) - abs(rng.gauss(0.0, 2.0))
        rows.append(
            {
                "time": start + timedelta(minutes=5 * i),
                "symbol": "NQ_100",
                "timeframe": Timeframe.M5.value,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume": 100.0 + rng.uniform(0, 500),
                "tick_count": 20 + rng.randint(0, 100),
                "buy_volume": None,
                "sell_volume": None,
                "vwap": None,
            }
        )
        price = new_price
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


def _spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _grab(pane: ChartPane, path: Path) -> None:
    QApplication.processEvents()
    pane.repaint()
    QApplication.processEvents()
    pix = pane.grab()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pix.save(str(path), "PNG")
    print(f"  saved {path.name}", flush=True)


def main() -> int:
    bootstrap()
    print("Chart pan/zoom validation")
    print(f"  output dir: {OUT_DIR}")

    df = _synth_six_months_m5()
    print(f"  generated {df.height:,} M5 bars over 180 days")

    pane = ChartPane()
    pane.resize(QSize(1500, 700))
    pane.show()
    _spin(100)

    # ─── after_default_zoom.png — the fix ─────────────────────────────
    pane.set_data(df)
    _spin(200)
    print("\n[1] capturing default-view (right-anchored, last 200 bars)…")
    _grab(pane, OUT_DIR / "after_default_zoom.png")

    # ─── before_full_zoom.png — the bug ───────────────────────────────
    # Reproduce the pre-fix state: force the view to span the full data
    # range. (The old `set_data` did this unconditionally.)
    vb = pane.view_box
    vb.setXRange(pane._data_x_min, pane._data_x_max, padding=0.02)  # type: ignore[attr-defined]
    _spin(200)
    print("\n[2] capturing full-range view (pre-fix behaviour, candles invisible)…")
    _grab(pane, OUT_DIR / "before_full_zoom.png")

    # ─── after_panned.png — show pan worked ───────────────────────────
    # Reset, then pan left a few times to demonstrate the navigation.
    pane._reset_to_default_view()  # type: ignore[attr-defined]
    _spin(50)
    # Pan 50 bars to the left (programmatic shift; in the GUI this is
    # a mouse-drag or arrow-key press).
    (xmin, xmax), _ = vb.viewRange()
    bar_spacing = (pane._natural_body_width or 1.0) / 0.7  # type: ignore[attr-defined]
    shift = bar_spacing * 50
    vb.setXRange(xmin - shift, xmax - shift, padding=0.0)
    _spin(100)
    print("\n[3] capturing panned-back view (50 bars to the left)…")
    _grab(pane, OUT_DIR / "after_panned_back_50_bars.png")

    pane.close()
    print("\nPASS: 3 screenshots saved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
