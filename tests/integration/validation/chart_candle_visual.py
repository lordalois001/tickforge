"""V-chart-candle-visual: iterate candle rendering until it matches
TradingView-style reference.

Primary source: 200 most-recent M5 bars from the local BarRepository
(real NQ_100 data, on-the-fly aggregated from `bars_1s`). Falls back
to synthetic NQ-style 200 bars only if the repository can't satisfy
the request — per CLAUDE.md "Visuelle Features = visuelles Verifikat",
real data is preferred for pixel-level verification because synthetic
seeds can accidentally hide bug classes that real-world variance
exposes.

Run:

    uv run python -m tests.integration.validation.chart_candle_visual                # auto
    uv run python -m tests.integration.validation.chart_candle_visual iter0_baseline.png

Append the filename as a single arg to override the default snapshot
name — useful when iterating ("iter1_cosmetic_pens.png" etc.).
"""

from __future__ import annotations

import asyncio
import math
import os
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import polars as pl
from PySide6.QtCore import QEventLoop, QSize, QTimer
from PySide6.QtWidgets import QApplication

from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import BAR_SCHEMA, Timeframe
from tradeview.gui.app import bootstrap
from tradeview.gui.panes.chart_pane import ChartPane

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "chart-candle-visual"
SYMBOL = "NQ_100"
TF = Timeframe.M5
N_BARS = 200


async def _load_real_m5_tail() -> pl.DataFrame | None:
    """Fetch the most recent ``N_BARS`` M5 bars for ``SYMBOL`` from the
    local BarRepository (on-the-fly aggregated from ``bars_1s`` after
    PR #28). Returns None if the DB is unreachable or the symbol has no
    data so the caller can fall back to synthetic."""
    try:
        async with BarRepository.from_settings() as repo:
            latest = await repo.latest_bar(SYMBOL, TF)
            if latest is None:
                return None
            end = latest.time + timedelta(minutes=TF.seconds // 60)
            # 200 M5 bars = 1000 minutes of context. Add an extra
            # day's buffer so weekend gaps don't shrink the count.
            start = end - timedelta(days=3)
            df = await repo.get_bars(SYMBOL, TF, start, end)
            if df.height == 0:
                return None
            # Tail to exactly N_BARS so the chart's default view shows
            # them all (DEFAULT_VISIBLE_BARS = 200).
            return df.tail(N_BARS)
    except Exception as exc:
        print(f"  [real-data] fetch failed: {exc}", flush=True)
        return None


def _synth_nq_m5_200() -> pl.DataFrame:
    """200 M5 bars with realistic NQ-ish OHLC.

    Each bar has a random open-close move + wider wicks (high above
    body, low below body) so wicks are *visible* and the candle bodies
    have substantial height. Deterministic via seeded RNG.
    """
    rng = random.Random(42)
    start = datetime(2024, 6, 1, 0, 0, tzinfo=UTC)
    n = 200
    rows = []
    price = 17_000.0
    for i in range(n):
        # Trending walk with mean reversion to make a recognisable shape.
        trend = math.sin(i / 30) * 50.0
        body_move = rng.gauss(0.0, 8.0) + trend * 0.05
        op = price
        cl = max(1.0, op + body_move)
        # Wicks: extend high/low beyond the body by an extra random amount.
        wick_up = abs(rng.gauss(0.0, 6.0))
        wick_dn = abs(rng.gauss(0.0, 6.0))
        hi = max(op, cl) + wick_up
        lo = min(op, cl) - wick_dn
        rows.append(
            {
                "time": start + timedelta(minutes=5 * i),
                "symbol": "NQ_100",
                "timeframe": Timeframe.M5.value,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume": 100.0 + rng.uniform(0, 300),
                "tick_count": 30 + rng.randint(0, 80),
                "buy_volume": None,
                "sell_volume": None,
                "vwap": None,
            }
        )
        price = cl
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
    print(f"Chart candle-visual validation → {OUT_DIR}")

    df = asyncio.run(_load_real_m5_tail())
    if df is None or df.height == 0:
        print("  real-data fetch returned nothing → falling back to synthetic.")
        df = _synth_nq_m5_200()
        source = "synthetic"
    else:
        source = f"real NQ_100 M5 ({df.height} bars)"
    print(f"  source: {source}")
    print(
        f"  first: O={df['open'][0]:.2f} H={df['high'][0]:.2f} "
        f"L={df['low'][0]:.2f} C={df['close'][0]:.2f}"
    )

    pane = ChartPane()
    pane.resize(QSize(1500, 700))
    pane.show()
    _spin(100)

    pane.set_data(df)
    _spin(200)

    snapshot_name = sys.argv[1] if len(sys.argv) > 1 else "iter0_baseline.png"
    _grab(pane, OUT_DIR / snapshot_name)

    # Also capture a zoom-out variant — show the whole 200-bar range
    # so the min-body-pixel guard can be visually verified.
    if "zoomout" not in snapshot_name:
        pane.view_box.setXRange(
            pane._data_x_min,
            pane._data_x_max + pane._natural_body_width,
            padding=0.0,
        )
        _spin(200)
        zoomout_name = snapshot_name.replace(".png", "_zoomout.png")
        _grab(pane, OUT_DIR / zoomout_name)

    pane.close()
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
