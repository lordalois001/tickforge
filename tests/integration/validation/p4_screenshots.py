"""V-P4: Generate the three Phase-4 PR screenshots.

Headless (offscreen) Qt run that:
  1. Loads ~90 days of real NQ_100 M5 bars from TimescaleDB.
  2. Builds `MainWindow` and pushes the data into the panes.
  3. Saves three PNGs under `docs/phase-4-screenshots/`:
     * `01_main_with_data.png` — full window, populated chart + volume.
     * `02_parameter_editor.png` — toolbar + parameter editor showing the
        IntParams of `_test_sma_crossover.py`.
     * `03_empty_state.png` — main window with an unregistered symbol so
        the empty-state hint is visible.

Run via:

    uv run python -m tests.integration.validation.p4_screenshots
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import Timeframe
from tickforge.discovery.registry import DiscoveryResult
from tickforge.gui.app import bootstrap
from tickforge.gui.main_window import MainWindow
from tickforge.strategy.base import Strategy

SYMBOL = "NQ_100"
TF = Timeframe.M5
LOOKBACK_DAYS = 90

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "phase-4-screenshots" / "after"


def _load_test_strategy() -> type[Strategy]:
    """Import strategies/_test_sma_crossover.py directly (registry skips
    `_*.py` by design; we want it here)."""
    here = Path(__file__).resolve()
    repo_root = next(p for p in here.parents if (p / "pyproject.toml").exists())
    path = repo_root / "strategies" / "_test_sma_crossover.py"
    spec = importlib.util.spec_from_file_location("_p4_strategy", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SmaCrossoverIndicatorBased  # type: ignore[no-any-return]


async def _fetch_bars() -> tuple[list[str], object]:
    """Return (symbols_list, df). df is the bar frame, or None if no data.

    Dukascopy ticks don't carry aggregated volume (only lot-indicative
    bid/ask volume per CLAUDE.md), so the M5 CAGG returns NULL volume
    and the volume pane would show nothing. For demonstration we
    synthesize a stand-in volume from the bar's price range —
    `(high - low) * 1000` — which gives a visually plausible bar height
    distribution. Real-feed data (e.g. ProjectX) will populate volume
    natively and this synthesis path is skipped."""
    import polars as pl  # noqa: PLC0415 — script-local

    async with BarRepository.from_settings() as repo:
        symbols = await repo.list_symbols()
        latest = await repo.latest_bar(SYMBOL, TF)
        if latest is None:
            return symbols, None
        end = latest.time + timedelta(seconds=TF.seconds)
        start = end - timedelta(days=LOOKBACK_DAYS)
        df = await repo.get_bars(SYMBOL, TF, start, end)
    # Synthesize volume if every row is NULL.
    if df.height > 0 and df["volume"].null_count() == df.height:
        synth = ((df["high"] - df["low"]) * 1000.0).cast(pl.Float64).alias("volume")
        df = df.with_columns(synth)
    return symbols, df


def _grab(win: MainWindow, path: Path) -> None:
    """Render the window into the offscreen surface then dump it to PNG.

    We pump the event loop a few times so QSplitter has a chance to
    apply stretch factors and pyqtgraph finishes its first paint."""
    for _ in range(5):
        QApplication.processEvents()
    win.repaint()
    QApplication.processEvents()
    pixmap = win.grab()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pixmap.save(str(path), "PNG")
    print(f"  saved {path.relative_to(OUT_DIR.parent.parent)}", flush=True)


def _setup_window_size(win: MainWindow) -> None:
    win.resize(QSize(1600, 1000))


def _select_symbol(win: MainWindow, symbol: str) -> None:
    """Ensure the symbol dropdown points at `symbol` if it's available."""
    idx = win.symbol_selector.findText(symbol)
    if idx >= 0:
        win.symbol_selector.setCurrentIndex(idx)
    win._current_symbol = symbol


def _populate_strategy_picker(win: MainWindow) -> None:
    """Hand-craft a DiscoveryResult so the underscore-prefixed test
    strategy makes it into the dropdown for the screenshot."""
    cls = _load_test_strategy()
    result = DiscoveryResult()
    result.strategies[cls.__name__] = cls
    win._discovered_strategies = dict(result.strategies)
    win.strategy_picker.set_discovery_result(result, source_dir="strategies")
    # Force the strategy change handler so the parameter editor builds.
    win._on_strategy_changed(cls.__name__)


async def main() -> int:
    bootstrap()
    print(f"Phase-4 screenshots → {OUT_DIR}")
    print("Fetching bars from TimescaleDB...")
    symbols, df = await _fetch_bars()
    print(f"  symbols in DB: {symbols}")
    if df is None or df.height == 0:
        print(
            "  WARN: no NQ_100 M5 bars in DB — running the script anyway,\n"
            "        but screenshot 1+2 will show the empty-state."
        )

    # ─── (1) Main window with real data ──────────────────────────────
    win = MainWindow()
    _setup_window_size(win)
    win.show()
    # Hide the parameters group-box for screenshot 1 — no strategy is
    # selected here, so an empty 'Parameters' frame would just steal
    # screen real estate.
    win._params_box.hide()
    win.symbol_selector.set_symbols(symbols or ["NQ_100"])
    _select_symbol(win, SYMBOL)
    win.timeframe_switch.set_timeframe(TF)
    win._current_timeframe = TF
    if df is not None and df.height > 0:
        win.chart_pane.set_data(df)
        win.volume_pane.set_data(df)
        win._range_label.setText(
            f"Range: {df['time'].min()!s}  →  {df['time'].max()!s}   ({df.height:,} bars)"
        )
        win._db_label.setText(f"DB: ok ({len(symbols)} symbols)")
        # Pump events to let the splitters settle, THEN re-set the
        # volume data — the splitter resize triggers a Y-autoRange that
        # overrides our first call to setYRange.
        for _ in range(5):
            QApplication.processEvents()
        win.volume_pane.set_data(df)
    _grab(win, OUT_DIR / "01_main_with_data.png")

    # ─── (2) Parameter editor visible ────────────────────────────────
    # Build a second MainWindow so geometry persistence doesn't bleed
    # between shots. Populate the strategy picker → parameter editor.
    win2 = MainWindow()
    _setup_window_size(win2)
    win2.show()
    win2.symbol_selector.set_symbols(symbols or ["NQ_100"])
    _select_symbol(win2, SYMBOL)
    win2.timeframe_switch.set_timeframe(TF)
    if df is not None and df.height > 0:
        win2.chart_pane.set_data(df)
        win2.volume_pane.set_data(df)
        for _ in range(5):
            QApplication.processEvents()
        win2.volume_pane.set_data(df)
    _populate_strategy_picker(win2)
    _grab(win2, OUT_DIR / "02_parameter_editor.png")

    # ─── (3) Empty state: unknown symbol ─────────────────────────────
    win3 = MainWindow()
    _setup_window_size(win3)
    win3.show()
    win3._params_box.hide()
    win3.symbol_selector.set_symbols(symbols or ["NQ_100"])
    win3.timeframe_switch.set_timeframe(TF)
    # Force the no-data render directly so we don't depend on a DB miss.
    win3._show_no_data("UNREGISTERED_SYMBOL", TF)
    win3._db_label.setText(f"DB: ok ({len(symbols)} symbols)")
    _grab(win3, OUT_DIR / "03_empty_state.png")

    print("\nDone. 3 PNGs written.")
    # Use the current UTC date in the log line so the screenshot
    # filenames don't shift on re-runs.
    _ = datetime.now(UTC)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
