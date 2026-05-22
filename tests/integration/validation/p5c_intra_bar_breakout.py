"""V-P5c-1: intra-bar vs close-based breakout — real-data validation.

Runs two strategies side-by-side on the same NQ_100 1-month M5 data
fetched from TimescaleDB:

* **BreakoutClose** — classic breakout: trigger BUY when a closed
  M5 bar's close is above the recent N-bar high. Detected at
  ``on_bar``.

* **BreakoutIntra** — same logic but the breakout is detected on
  ``on_bar_update`` when ``forming_bar.high`` exceeds the recent
  N-bar high *within* the bar, not waiting for the close.

The expectation is the same one the Phase-5c spec calls out:
intra-bar triggers earlier, so the intra-bar variant should produce
**more trades**, often with **earlier entries** and **smaller
average sizes per trade** (the breakout might fade by the close).

Output:

* Side-by-side counts of bars, trades, final P&L, average trade
  duration, average entry-time delta vs the close-based variant.
* Per-trade entry/exit timestamps written to
  ``docs/phase-5c-validation/breakout_compare.csv`` for later
  inspection.

Run::

    uv run python -m tests.integration.validation.p5c_intra_bar_breakout
"""

from __future__ import annotations

import asyncio
import csv
import sys
from datetime import timedelta
from pathlib import Path

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.aggregation.tick_aggregator import TickAggregator
from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

SYMBOL = "NQ_100"
PRIMARY_TF = Timeframe.M5
LOOKBACK_DAYS = 30
LOOKBACK_BARS = 20  # the breakout "recent N-bar high" window

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "phase-5c-validation"


# ─── strategies ──────────────────────────────────────────────────────────────


class BreakoutClose(Strategy):
    """Breakout detected only when an M5 bar closes above the
    recent-N-bar high. Classic close-based pattern, no opt-in."""

    name = "BreakoutClose"
    version = "0.1.0"
    timeframes = (PRIMARY_TF,)
    hidden = True

    def __init__(self) -> None:
        # Rolling window of recent closes used for the breakout threshold.
        self.recent_highs: list[float] = []
        self.position_open: bool = False

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if len(self.recent_highs) >= LOOKBACK_BARS:
            threshold = max(self.recent_highs[-LOOKBACK_BARS:])
            if not self.position_open and bar.close > threshold:
                ctx.buy(qty=1)
                self.position_open = True
            elif self.position_open and bar.close < threshold * 0.995:
                # Simple exit: trailed stop on 0.5% drop below threshold.
                pos = ctx.position()
                if pos.qty > 0:
                    ctx.sell(qty=pos.qty)
                    self.position_open = False
        self.recent_highs.append(bar.high)


class BreakoutIntra(Strategy):
    """Same breakout logic but the threshold is checked against
    ``forming_bar.high`` on every 1s update. Triggers in the very
    second the forming high breaks above the recent N-bar high,
    not at the next M5 close."""

    name = "BreakoutIntra"
    version = "0.1.0"
    timeframes = (PRIMARY_TF,)
    uses_bar_updates = True
    hidden = True

    def __init__(self) -> None:
        self.recent_highs: list[float] = []
        self.position_open: bool = False
        # Latched threshold so we don't re-evaluate it 60x per bar.
        # Refreshed on every closed bar in on_bar_update(is_closed=True).
        self.threshold: float | None = None

    def on_bar_update(
        self,
        ctx: StrategyContext,
        forming_bar: Bar,
        is_closed: bool,
    ) -> None:
        if is_closed:
            # Treat the close-update as the bar-close moment for the
            # rolling window. Append the just-closed high and refresh
            # the threshold for the next bar.
            self.recent_highs.append(forming_bar.high)
            if len(self.recent_highs) >= LOOKBACK_BARS:
                self.threshold = max(self.recent_highs[-LOOKBACK_BARS:])
            return
        # Live-forming update: react if the threshold has been latched.
        if self.threshold is None:
            return
        if not self.position_open and forming_bar.high > self.threshold:
            ctx.buy(qty=1)
            self.position_open = True
            # Bump threshold up so we don't re-enter on the same break.
            self.threshold = forming_bar.high
        elif self.position_open and forming_bar.low < self.threshold * 0.995:
            pos = ctx.position()
            if pos.qty > 0:
                ctx.sell(qty=pos.qty)
                self.position_open = False

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # All decision logic is in on_bar_update; on_bar is no-op so
        # we still receive the closed bar in ctx.history.
        pass


# ─── data fetch ──────────────────────────────────────────────────────────────


async def _fetch_bars() -> tuple[list[Bar], SymbolInfo]:
    async with BarRepository.from_settings() as repo:
        info = await repo.symbol_info(SYMBOL)
        latest = await repo.latest_bar(SYMBOL, Timeframe.S1)
        if latest is None:
            return [], info
        end = latest.time + timedelta(seconds=1)
        start = end - timedelta(days=LOOKBACK_DAYS)
        s1_df = await repo.get_bars(SYMBOL, Timeframe.S1, start, end)
    s1_bars = list(TickAggregator.iter_bars(s1_df))
    return s1_bars, info


# ─── run + compare ───────────────────────────────────────────────────────────


def _run(strategy: Strategy, bars: list[Bar], info: SymbolInfo) -> dict[str, object]:
    """Run the engine and return a compact summary dict."""
    result = BacktestEngine().run_with_bars(
        strategy=strategy,
        bars=bars,
        symbol_info=info,
        initial_cash=100_000.0,
        close_open_positions_at_end=True,
    )
    return {
        "n_trades": len(result.trades),
        "final_cash": result.final_cash,
        "pnl": result.final_cash - 100_000.0,
        "avg_duration_s": (
            sum((t.exit.time - t.entry.time).total_seconds() for t in result.trades)
            / max(len(result.trades), 1)
        ),
        "trades": [
            (t.entry.time, t.exit.time, t.entry.price, t.exit.price, t.gross_pnl)
            for t in result.trades
        ],
    }


def _write_compare_csv(close_summary: dict, intra_summary: dict, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "variant",
                "trade_idx",
                "entry_time",
                "exit_time",
                "entry_price",
                "exit_price",
                "gross_pnl",
            ]
        )
        for i, t in enumerate(close_summary["trades"]):  # type: ignore[arg-type]
            w.writerow(["close", i, *t])
        for i, t in enumerate(intra_summary["trades"]):  # type: ignore[arg-type]
            w.writerow(["intra", i, *t])


async def main() -> int:
    print(f"V-P5c-1: intra-bar vs close-based breakout on {SYMBOL}")
    print(f"  Lookback: {LOOKBACK_DAYS}d, breakout window: {LOOKBACK_BARS} bars")

    print("\n[1] Fetching bars from TimescaleDB...")
    bars, info = await _fetch_bars()
    if not bars:
        print("  FAIL: no data in DB for NQ_100. Aborting.")
        return 1
    print(f"  S1 bars: {len(bars):,}")

    print("\n[2] Running BreakoutClose (uses_bar_updates=False)...")
    close_summary = _run(BreakoutClose(), bars, info)
    print(
        f"  trades={close_summary['n_trades']:>3}  "
        f"pnl=${close_summary['pnl']:>+10.2f}  "
        f"avg_duration={close_summary['avg_duration_s']:>8.1f}s"
    )

    print("\n[3] Running BreakoutIntra (uses_bar_updates=True)...")
    intra_summary = _run(BreakoutIntra(), bars, info)
    print(
        f"  trades={intra_summary['n_trades']:>3}  "
        f"pnl=${intra_summary['pnl']:>+10.2f}  "
        f"avg_duration={intra_summary['avg_duration_s']:>8.1f}s"
    )

    print("\n[4] Comparison")
    n_close = close_summary["n_trades"]
    n_intra = intra_summary["n_trades"]
    if n_intra > n_close:
        print(
            f"  EXPECTED: intra-bar produced more trades "
            f"({n_intra} > {n_close}) -- early triggers fired"
        )
    elif n_intra == n_close:
        print(
            f"  NEUTRAL: same trade count ({n_close}). Could mean the "
            f"breakout always confirms at close anyway in this window."
        )
    else:
        print(
            f"  UNEXPECTED: intra-bar produced fewer trades "
            f"({n_intra} < {n_close}). Investigate -- early entries "
            f"might be tripping the exit rule too soon."
        )

    # Per-trade comparison of entry times: for each intra trade,
    # find the nearest-in-time close trade and report the delta.
    paired = []
    close_entries = [t[0] for t in close_summary["trades"]]  # type: ignore[index]
    for t in intra_summary["trades"]:  # type: ignore[union-attr]
        intra_entry = t[0]
        if close_entries:
            nearest = min(close_entries, key=lambda e: abs((e - intra_entry).total_seconds()))
            delta_s = (intra_entry - nearest).total_seconds()
            paired.append(delta_s)
    if paired:
        early = sum(1 for d in paired if d < 0)
        avg_delta = sum(paired) / len(paired)
        print(
            f"  Per-trade entry-time delta (intra vs nearest close): "
            f"avg {avg_delta:+.1f}s, {early}/{len(paired)} intra entries earlier"
        )

    print(f"\n[5] Writing per-trade CSV to {OUT_DIR / 'breakout_compare.csv'}")
    _write_compare_csv(close_summary, intra_summary, OUT_DIR / "breakout_compare.csv")
    print("  Done.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
