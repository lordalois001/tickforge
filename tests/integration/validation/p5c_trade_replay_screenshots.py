"""V-P5c-Part2: Trade-Replay-Mode validation + screenshots (headless Qt).

Self-contained validation that DOES NOT require TimescaleDB. We construct
a synthetic 1-second bar stream + a Phase-5c bracket-modifying strategy,
run the backtest, then open MainWindow, drop the result in via the same
``_on_run_finished`` path the real GUI uses, click ▶ on the first trade,
and capture 4 PNGs at staged replay positions so the PR reviewer can see
the forming higher-TF bar actually grow second by second.

Run:

    uv run python -m tests.integration.validation.p5c_trade_replay_screenshots

Outputs:

    docs/phase-5c-part2-screenshots/
        01_initial_full_replay.png
        02_trade_replay_start.png
        03_trade_replay_mid_forming.png
        04_trade_replay_after_modify_sl.png
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QSettings, QSize, QTimer
from PySide6.QtWidgets import QApplication

from tickforge.backtest.engine import BacktestEngine
from tickforge.data.aggregation.bar_builder import BarBuilder
from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.storage.repository import BarRepository
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.gui.app import bootstrap
from tickforge.gui.main_window import MainWindow
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

SYMBOL = "DEMO"
PRIMARY_TF = Timeframe.M1
N_S1_BARS = 60 * 12  # 12 minutes of 1s data
OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "phase-5c-part2-screenshots"


# ─── Strategy that opens a bracket + modifies SL once intra-bar ─────────────


class _DemoStrategy(Strategy):
    version = "0.1.0"
    timeframes = (PRIMARY_TF,)
    uses_bar_updates = True  # Phase 5c Part 1 opt-in

    def __init__(self) -> None:
        super().__init__()
        self._parent_id: int | None = None
        self._modified: bool = False

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # First M1 close: open a long bracket.
        if self._parent_id is None:
            from tickforge.backtest.types import OrderSide  # noqa: PLC0415

            self._parent_id = ctx.submit_bracket(
                OrderSide.BUY,
                qty=1,
                stop_price=bar.close - 5.0,
                target_price=bar.close + 10.0,
            )

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        # Intra-bar: once the position has run a bit in profit, trail SL up.
        if is_closed or self._modified or self._parent_id is None:
            return
        pos = ctx.position()
        if pos.is_flat():
            return
        # Trail SL to entry + 2 once the forming bar is 5 above entry.
        if forming_bar.close - pos.avg_entry_price >= 5.0:
            try:
                ctx.modify_sl(self._parent_id, new_sl=pos.avg_entry_price + 2.0)
                self._modified = True
            except ValueError:
                pass


def _make_s1_bars() -> list[Bar]:
    """Synthetic 1s bars with realistic intra-bar movement.

    Each second has a different open/close + intra-bar swing, so the
    aggregated M1 candles have proper bodies + wicks instead of doji
    lines. We seed an RNG for reproducibility — same screenshot every
    run.
    """
    import random  # noqa: PLC0415

    rng = random.Random(42)
    t0 = datetime(2024, 6, 1, 9, 30, tzinfo=UTC)
    bars: list[Bar] = []
    price = 100.0
    for i in range(N_S1_BARS):
        # Drift strongly up + per-second random tick so the bracket's
        # TP (entry + 10) is reliably filled before the window ends.
        drift = 0.030  # ~18 USD over 600s
        step = drift + rng.gauss(0.0, 0.08)
        new_price = max(0.01, price + step)
        op = price
        cl = new_price
        hi = max(op, cl) + abs(rng.gauss(0.0, 0.08))
        lo = min(op, cl) - abs(rng.gauss(0.0, 0.08))
        bars.append(
            Bar(
                time=t0 + timedelta(seconds=i),
                symbol=SYMBOL,
                timeframe=Timeframe.S1,
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=10.0 + rng.uniform(0, 20),
                tick_count=10,
            )
        )
        price = new_price
    return bars


def _to_primary(s1_bars: list[Bar], symbol: str = SYMBOL) -> list[Bar]:
    builder = BarBuilder(symbol=symbol, timeframe=PRIMARY_TF)
    out: list[Bar] = []
    for s in s1_bars:
        closed = builder.push_bar(s)
        if closed is not None:
            out.append(closed)
    return out


# ─── Real-data probe ────────────────────────────────────────────────────────


async def _try_load_real_data(
    *,
    min_bars: int = 60 * 60,
    days_back: int = 1,
) -> tuple[list[Bar], SymbolInfo] | None:
    """Probe the local BarRepository and return (s1_bars, info) for the
    first symbol with at least `min_bars` 1s bars in the last
    `days_back` day(s). Returns None if no symbol qualifies (DB empty,
    only stale data, or connection error)."""
    try:
        async with BarRepository.from_settings() as repo:
            symbols = await repo.list_symbols()
            if not symbols:
                return None
            for sym in symbols:
                latest = await repo.latest_bar(sym, Timeframe.S1)
                if latest is None:
                    continue
                end = latest.time + timedelta(seconds=1)
                start = end - timedelta(days=days_back)
                df = await repo.get_bars(sym, Timeframe.S1, start, end)
                if df.height < min_bars:
                    continue
                s1_bars = list(TickAggregator.iter_bars(df))
                info = await repo.symbol_info(sym)
                return s1_bars, info
    except Exception as exc:  # pragma: no cover — DB-error path
        print(f"  [real-data] probe failed: {exc}")
        return None
    return None


def _spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _grab(win: MainWindow, path: Path) -> None:
    for _ in range(5):
        QApplication.processEvents()
    win.repaint()
    QApplication.processEvents()
    pix = win.grab()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pix.save(str(path), "PNG")
    print(f"  saved {path.name}", flush=True)


def main() -> int:  # noqa: PLR0912, PLR0915 — validation script, intentionally inline
    bootstrap()
    # Wipe the MainWindow QSettings before constructing so a stale
    # restored state (e.g. a previous interactive session's tiny chart
    # pane) can't crush the validation screenshots. The user's real
    # window settings live in this same store, so we only do this here
    # in the headless validation script.
    s = QSettings("TickForge", "TickForge")
    for key in (
        "MainWindow/geometry",
        "MainWindow/state",
        "MainWindow/splitter",
        "MainWindow/sidebar_splitter",
        "MainWindow/outer_splitter",
    ):
        s.remove(key)
    s.sync()

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("auto", "real", "synthetic"),
        default="auto",
        help=(
            "Data source: 'auto' probes the local BarRepository first and "
            "falls back to synthetic; 'real' insists on real data and "
            "fails when none is available; 'synthetic' skips the DB probe."
        ),
    )
    args = parser.parse_args()

    print("Phase 5c Part 2 Trade-Replay validation")
    print(f"  output dir: {OUT_DIR}")
    print(f"  mode: {args.mode}")

    s1_bars: list[Bar]
    primary_bars: list[Bar]
    info: SymbolInfo
    used_real = False

    if args.mode in ("auto", "real"):
        probe = asyncio.run(_try_load_real_data())
        if probe is not None:
            real_s1, real_info = probe
            print(
                f"\n[1] real data found: {real_info.symbol} → "
                f"{len(real_s1):,} S1 bars from "
                f"{real_s1[0].time} to {real_s1[-1].time}"
            )
            s1_bars = real_s1
            primary_bars = _to_primary(s1_bars, symbol=real_info.symbol)
            info = real_info
            used_real = True
        elif args.mode == "real":
            print("  FAIL: --mode real requested but no symbol has enough 1s bars in DB.")
            print("  Ingest data first, e.g.:")
            print("    uv run tickforge ingest dukascopy --symbol NQ_100 --years 1")
            return 1

    if not used_real:
        s1_bars = _make_s1_bars()
        primary_bars = _to_primary(s1_bars)
        info = SymbolInfo(
            symbol=SYMBOL,
            asset_class=AssetClass.FUTURE,
            tick_size=0.25,
            tick_value=12.50,
        )
        print(f"\n[1] synthetic data: {len(s1_bars):,} S1 bars")

    print(f"  running backtest with _DemoStrategy on {info.symbol}...")
    # Adapt the strategy to the real symbol if needed — the demo
    # strategy's `_make_s1_bars` produces SYMBOL="DEMO" but real data
    # carries its own symbol; the strategy itself doesn't pin a symbol
    # so the engine adapts automatically.
    result = BacktestEngine().run_with_bars(
        strategy=_DemoStrategy(),
        bars=s1_bars,
        symbol_info=info,
    )
    n_trades = len(result.trades)
    n_modifies = sum(
        1
        for e in result.event_log
        if e.type.value == "order_sl_tp_updated"  # type: ignore[union-attr]
    )
    print(f"  trades: {n_trades}   ORDER_SL_TP_UPDATED events: {n_modifies}")
    if n_trades == 0:
        print("  FAIL: strategy didn't trade. Aborting.")
        return 1

    win = MainWindow()
    win.resize(QSize(1400, 900))
    # Cap bottom_tabs' minimum + maximum height BEFORE show so the
    # outer splitter's setSizes is actually honored — without this the
    # tab widget's natural sizeHint (~700px, dominated by the
    # OptimizerTab form) crushes the chart-stack to ~200px and the
    # candles render as a thin strip.
    win.bottom_tabs.setMaximumHeight(220)
    win.bottom_tabs.setMinimumHeight(120)
    win.show()
    _spin(50)
    win._replay_bars = primary_bars  # type: ignore[attr-defined]
    win._on_run_finished(result)  # type: ignore[attr-defined]
    # Re-force the splits after _on_run_finished (which sets the inner
    # splitter to its own preferences).
    win._outer_splitter.setSizes([700, 200])  # type: ignore[attr-defined]
    win._splitter.setSizes([700, 0, 0, 0])  # type: ignore[attr-defined]
    _spin(200)

    print("\n[debug] layout sizes after _on_run_finished:")
    print(f"  outer_splitter sizes: {win._outer_splitter.sizes()}")  # type: ignore[attr-defined]
    print(f"  inner _splitter sizes: {win._splitter.sizes()}")  # type: ignore[attr-defined]
    print(f"  chart_pane geometry: w={win.chart_pane.width()} h={win.chart_pane.height()}")
    print(f"  window size: w={win.width()} h={win.height()}")

    # Push the M1 bars into the chart pane explicitly so the "initial"
    # screenshot shows candles. (In the real GUI flow the chart is fed
    # by the symbol-selector path, not by the Strategy-Tester run.)
    import polars as pl  # noqa: PLC0415

    from tickforge.data.types import BAR_SCHEMA  # noqa: PLC0415

    primary_df = pl.DataFrame(
        [
            {
                "time": b.time,
                "symbol": b.symbol,
                "timeframe": b.timeframe.value,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "tick_count": b.tick_count,
                "buy_volume": b.buy_volume,
                "sell_volume": b.sell_volume,
                "vwap": b.vwap,
            }
            for b in primary_bars
        ],
        schema=BAR_SCHEMA,
    )
    win.chart_pane.set_data(primary_df)

    print("\n[2] capturing initial full-replay state...")
    _spin(150)
    _grab(win, OUT_DIR / "01_initial_full_replay.png")

    # ─── Trade-Replay flow ─────────────────────────────────────────────────
    target_trade = result.trades[0]
    s1_window = [
        b
        for b in s1_bars
        if target_trade.entry.time - timedelta(seconds=60)
        <= b.time
        <= target_trade.exit.time + timedelta(seconds=60)
    ]
    print(f"\n[3] entering trade-replay (s1 window: {len(s1_window)} bars)...")
    win._enter_trade_replay(  # type: ignore[attr-defined]
        target_trade,
        s1_bars=s1_window,
        primary_tf=PRIMARY_TF,
        autoplay=False,
    )
    # Slow the animation down to 200 ms / 1s-bar so the user can see
    # the forming bar build up gradually (default ReplaySpeed.TEN is
    # 100ms/tick = 10x realtime, too fast for visual confirmation).
    if win._trade_replay_controller is not None:  # type: ignore[attr-defined]
        win._trade_replay_controller.set_ms_per_tick(200)  # type: ignore[attr-defined]
    ctrl = win._trade_replay_controller  # type: ignore[attr-defined]
    assert ctrl is not None, "trade replay controller missing after enter"

    print("\n[debug] post enter_trade_replay:")
    vb = win.chart_pane.view_box
    print(f"  view-range X: {vb.viewRange()[0]}")
    print(f"  view-range Y: {vb.viewRange()[1]}")
    print(f"  sl_line: present={win.chart_pane._sl_line is not None}")  # type: ignore[attr-defined]
    if win.chart_pane._sl_line is not None:  # type: ignore[attr-defined]
        sl = win.chart_pane._sl_line  # type: ignore[attr-defined]
        print(
            f"    sl_line.value()={sl.value()} visible={sl.isVisible()} pen={sl.pen.color().name()}"
        )
    tp = win.chart_pane._tp_line  # type: ignore[attr-defined]
    if tp is not None:
        print(f"  tp_line.value()={tp.value()} visible={tp.isVisible()}")
    em = win.chart_pane._entry_marker  # type: ignore[attr-defined]
    if em is not None:
        print(f"  entry_marker: visible={em.isVisible()} npts={len(em.getData()[0])}")
    print("  primary_bars OHLC sample (first 3):")
    for b in primary_bars[:3]:
        print(
            f"    {b.time.strftime('%H:%M:%S')}"
            f" O={b.open:.2f} H={b.high:.2f} L={b.low:.2f} C={b.close:.2f}"
        )

    # Position 1: right after enter (idx 0 — just window-start).
    _spin(150)
    _grab(win, OUT_DIR / "02_trade_replay_start.png")

    # Position 2: half-way through the forming higher-TF bar around the
    # trade-entry-time so the user sees a partial M1 candle.
    entry_idx = next(
        (i for i, b in enumerate(s1_window) if b.time >= target_trade.entry.time),
        0,
    )
    half_into_first_m1 = min(ctrl.total_bars - 1, entry_idx + (PRIMARY_TF.seconds // 2))
    ctrl.seek(half_into_first_m1)
    _spin(150)
    _grab(win, OUT_DIR / "03_trade_replay_mid_forming.png")

    # Position 3: past the SL-modify event (if any). The chart's SL line
    # should jump to the new value.
    modify_idx = ctrl.total_bars - 5
    for e in result.event_log:
        if e.type.value != "order_sl_tp_updated":  # type: ignore[union-attr]
            continue
        if int(e.data.get("parent_id", -1)) != target_trade.entry.order_id:
            continue
        # Find the s1 index just past the modify time.
        modify_idx = next(
            (i for i, b in enumerate(s1_window) if b.time >= e.time),
            modify_idx,
        )
        break
    ctrl.seek(modify_idx)
    _spin(150)
    _grab(win, OUT_DIR / "04_trade_replay_after_modify_sl.png")

    # Quick consistency assertions.
    assert len(ctrl.closed_higher_tf_bars) >= 1, "expected ≥ 1 closed M1 bar by mid replay"
    print("\nPASS: 4 screenshots saved + closed-bars accumulated correctly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
