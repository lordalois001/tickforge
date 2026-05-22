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

import math
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QSize, QTimer
from PySide6.QtWidgets import QApplication

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.aggregation.bar_builder import BarBuilder
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.gui.app import bootstrap
from tradeview.gui.main_window import MainWindow
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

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
            from tradeview.backtest.types import OrderSide  # noqa: PLC0415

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
    """Synthetic price walk with a clear up-move so the bracket fills its TP."""
    t0 = datetime(2024, 6, 1, 9, 30, tzinfo=UTC)
    bars: list[Bar] = []
    for i in range(N_S1_BARS):
        # Slow ramp upward with a wave.
        base = 100.0 + i * 0.02 + math.sin(i / 30) * 0.5
        bars.append(
            Bar(
                time=t0 + timedelta(seconds=i),
                symbol=SYMBOL,
                timeframe=Timeframe.S1,
                open=base,
                high=base + 0.15,
                low=base - 0.15,
                close=base,
                volume=20.0,
                tick_count=10,
            )
        )
    return bars


def _to_primary(s1_bars: list[Bar]) -> list[Bar]:
    builder = BarBuilder(symbol=SYMBOL, timeframe=PRIMARY_TF)
    out: list[Bar] = []
    for s in s1_bars:
        closed = builder.push_bar(s)
        if closed is not None:
            out.append(closed)
    return out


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


def main() -> int:  # noqa: PLR0915 — validation script, intentionally inline
    bootstrap()
    print("Phase 5c Part 2 Trade-Replay validation")
    print(f"  output dir: {OUT_DIR}")

    s1_bars = _make_s1_bars()
    primary_bars = _to_primary(s1_bars)
    info = SymbolInfo(
        symbol=SYMBOL,
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )

    print(f"\n[1] running synthetic backtest ({len(s1_bars):,} S1 bars)...")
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
    # Tilt the splitter so the chart pane gets more vertical room — the
    # default layout is fine in real use but cramped in screenshots.
    win._splitter.setSizes([600, 0, 0, 0])  # type: ignore[attr-defined]
    win.show()
    win._replay_bars = primary_bars  # type: ignore[attr-defined]
    win._on_run_finished(result)  # type: ignore[attr-defined]

    # Push the M1 bars into the chart pane explicitly so the "initial"
    # screenshot shows candles. (In the real GUI flow the chart is fed
    # by the symbol-selector path, not by the Strategy-Tester run.)
    import polars as pl  # noqa: PLC0415

    from tradeview.data.types import BAR_SCHEMA  # noqa: PLC0415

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
    ctrl = win._trade_replay_controller  # type: ignore[attr-defined]
    assert ctrl is not None, "trade replay controller missing after enter"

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
