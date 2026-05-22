"""Debug: why does AsiaFakeout fire 0 trades on NQ_100 M5?

User report: 0 trades on 3 months of NQ_100 M5 even with very loose
params (min_asia_box=5, max=200, min_fakeout=2, max=100). This script
runs the strategy by hand on 1 week of M5 bars and logs per-bar state
so we can spot which gate is rejecting every potential entry.

We deliberately bypass the BacktestEngine here — the goal is to see
the strategy's own internal state machine, not to validate engine
plumbing. A minimal stub ``DebugContext`` provides only the API
AsiaFakeout actually calls (``ctx.now``, ``ctx.position().is_flat()``,
``ctx.indicator("atr").value``, ``ctx.submit_bracket``, ``ctx.log``).

Output is two CSVs in tests/integration/validation/_debug_out:

* ``per_bar.csv`` — one row per M5 bar with all gate states.
* ``summary.txt`` — counters that show how many bars reached each
  gate. The first gate to drop to zero is the bug.

Run with:
    uv run python -m tests.integration.validation.debug_asia_fakeout_zero_trades

Set DEBUG_LIMIT=N env var to cap bars logged (default 1 week).
"""

from __future__ import annotations

import asyncio
import csv
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from strategies.asia_fakeout import AsiaFakeout

from tradeview.data.aggregation.tick_aggregator import TickAggregator
from tradeview.data.storage.repository import BarRepository
from tradeview.data.types import Bar, Timeframe
from tradeview.indicators.volatility import ATR

SYMBOL = "NQ_100"
DEFAULT_DAYS = int(os.environ.get("DEBUG_LIMIT", "7"))
OUT_DIR = Path(__file__).parent / "_debug_out"
OUT_DIR.mkdir(exist_ok=True)


# ─── Minimal context stub ─────────────────────────────────────────────


@dataclass
class _StubPosition:
    qty: int = 0

    def is_flat(self) -> bool:
        return self.qty == 0


@dataclass
class _StubIndicator:
    """Wraps an `ATR` so the strategy gets `.value` like a real one."""

    inner: ATR

    @property
    def value(self) -> float | None:
        return self.inner.value


@dataclass
class DebugContext:
    """Stub StrategyContext that captures intent + drives an ATR."""

    now: datetime = datetime.min.replace(tzinfo=UTC)
    _position: _StubPosition = field(default_factory=_StubPosition)
    _atr_cache: dict[int, _StubIndicator] = field(default_factory=dict)
    bracket_calls: list[dict[str, Any]] = field(default_factory=list)
    log_events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def position(self) -> _StubPosition:
        return self._position

    def indicator(self, name: str, **params: Any) -> _StubIndicator:
        if name != "atr":
            raise NotImplementedError(f"unsupported indicator in debug stub: {name}")
        period = int(params.get("period", 14))
        if period not in self._atr_cache:
            self._atr_cache[period] = _StubIndicator(ATR(period=period, timeframe=Timeframe.M5))
        return self._atr_cache[period]

    def submit_bracket(self, **kwargs: Any) -> int:
        self.bracket_calls.append(kwargs)
        return len(self.bracket_calls)

    def log(self) -> structlog.stdlib.BoundLogger:
        events = self.log_events

        class _Capturing:
            def info(self, event: str, **kv: Any) -> None:
                events.append((event, kv))

            def __getattr__(self, _: str) -> Any:
                return self.info

        return _Capturing()  # type: ignore[return-value]

    def feed_atr(self, bar: Bar) -> None:
        for ind in self._atr_cache.values():
            ind.inner.update(bar)


# ─── Driver ───────────────────────────────────────────────────────────


@dataclass
class GateCounts:
    bars_total: int = 0
    in_asia: int = 0
    in_london: int = 0
    box_ready: int = 0  # asia_high/low set
    box_size_ok: int = 0  # asia_box_pips in range
    flat_and_first_trade: int = 0  # ctx.position flat + not traded yet
    atr_ready: int = 0
    fakeout_up_seen: int = 0
    fakeout_down_seen: int = 0
    closed_back_inside: int = 0
    long_signal: int = 0
    short_signal: int = 0


async def main() -> int:  # noqa: PLR0912, PLR0915 — debug walker, branching is the point
    structlog.configure(
        processors=[structlog.dev.ConsoleRenderer()],
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    print(f"[debug] symbol={SYMBOL} timeframe=M5 days={DEFAULT_DAYS}")

    # Locate latest bar to anchor the lookback window.
    async with BarRepository.from_settings() as repo:
        latest = await repo.latest_bar(SYMBOL, Timeframe.M5)
        if latest is None:
            print(f"[debug] no bars for {SYMBOL} in the M5 timeframe — aborting")
            return 1
        end = latest.time + timedelta(seconds=Timeframe.M5.seconds)
        start = end - timedelta(days=DEFAULT_DAYS)
        print(f"[debug] window: {start.isoformat()} → {end.isoformat()}")
        df = await repo.get_bars(SYMBOL, Timeframe.M5, start, end)

    print(f"[debug] fetched {df.height:,} M5 bars")
    if df.height == 0:
        return 1

    # Use very loose params per user's report.
    strat = AsiaFakeout.from_params(
        {
            "min_asia_box_pips": 5.0,
            "max_asia_box_pips": 200.0,
            "min_fakeout_pips": 2.0,
            "max_fakeout_pips": 100.0,
            # Pip-size 1.0 means "1 pip = 1 NQ point". Default already
            # but make it explicit so the debug log is unambiguous.
            "pip_size": 1.0,
        }
    )
    ctx = DebugContext()
    counts = GateCounts()
    bars = list(TickAggregator.iter_bars(df))

    # Pre-warm ATR slot so .indicator() returns a real handle.
    _ = ctx.indicator("atr", period=int(strat.atr_period))

    strat.on_start(ctx)

    per_bar_path = OUT_DIR / "per_bar.csv"
    fieldnames = [
        "time",
        "open",
        "high",
        "low",
        "close",
        "session_id",
        "minute",
        "in_asia",
        "in_london",
        "asia_high",
        "asia_low",
        "asia_box_pips",
        "box_size_ok",
        "last_fakeout_side",
        "furthest_up",
        "furthest_down",
        "atr",
        "traded_this_session",
        "would_enter",
    ]
    with per_bar_path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()

        for bar in bars:
            counts.bars_total += 1

            # Refresh ctx clock + push to ATR before on_bar so the
            # strategy's `ctx.indicator("atr").value` is current.
            ctx.now = bar.time + timedelta(seconds=Timeframe.M5.seconds - 1)
            ctx.feed_atr(bar)

            # Snapshot pre-call state so we can compute what gates the
            # strategy will see.
            pre_session = strat._session_id(ctx.now)
            minute = strat._minute_of_day(ctx.now)
            in_asia = strat._in_session(
                minute, int(strat.asia_session_start), int(strat.asia_session_end)
            )
            in_london = strat._in_session(
                minute, int(strat.london_session_start), int(strat.london_session_end)
            )
            if in_asia:
                counts.in_asia += 1
            if in_london:
                counts.in_london += 1

            n_before_bracket = len(ctx.bracket_calls)
            strat.on_bar(ctx, bar)
            entered = len(ctx.bracket_calls) > n_before_bracket

            # Post-call snapshot of internal state.
            asia_box_pips: float | None = None
            box_size_ok = False
            if strat.asia_high is not None and strat.asia_low is not None:
                counts.box_ready += 1
                asia_box_pips = strat._price_to_pips(strat.asia_high - strat.asia_low)
                box_size_ok = (
                    asia_box_pips >= strat.min_asia_box_pips
                    and asia_box_pips <= strat.max_asia_box_pips
                )
                if box_size_ok:
                    counts.box_size_ok += 1

            if strat.last_fakeout_side == "up":
                counts.fakeout_up_seen += 1
            elif strat.last_fakeout_side == "down":
                counts.fakeout_down_seen += 1

            atr_val = ctx.indicator("atr", period=int(strat.atr_period)).value
            if atr_val is not None:
                counts.atr_ready += 1

            if entered:
                last = ctx.bracket_calls[-1]
                side = str(last.get("side", "?"))
                if "BUY" in side.upper():
                    counts.long_signal += 1
                else:
                    counts.short_signal += 1

            writer.writerow(
                {
                    "time": bar.time.isoformat(),
                    "open": f"{bar.open:.2f}",
                    "high": f"{bar.high:.2f}",
                    "low": f"{bar.low:.2f}",
                    "close": f"{bar.close:.2f}",
                    "session_id": pre_session.isoformat(),
                    "minute": minute,
                    "in_asia": int(in_asia),
                    "in_london": int(in_london),
                    "asia_high": (f"{strat.asia_high:.2f}" if strat.asia_high is not None else ""),
                    "asia_low": (f"{strat.asia_low:.2f}" if strat.asia_low is not None else ""),
                    "asia_box_pips": (f"{asia_box_pips:.2f}" if asia_box_pips is not None else ""),
                    "box_size_ok": int(box_size_ok),
                    "last_fakeout_side": strat.last_fakeout_side or "",
                    "furthest_up": (
                        f"{strat.furthest_fakeout_high:.2f}"
                        if strat.furthest_fakeout_high is not None
                        else ""
                    ),
                    "furthest_down": (
                        f"{strat.furthest_fakeout_low:.2f}"
                        if strat.furthest_fakeout_low is not None
                        else ""
                    ),
                    "atr": f"{atr_val:.4f}" if atr_val is not None else "",
                    "traded_this_session": int(strat.traded_this_session),
                    "would_enter": int(entered),
                }
            )

    summary_path = OUT_DIR / "summary.txt"
    lines = [
        f"AsiaFakeout debug summary — {SYMBOL} M5, {DEFAULT_DAYS} days",
        f"window: {start.isoformat()} → {end.isoformat()}",
        f"params: asia=[{int(strat.asia_session_start)},{int(strat.asia_session_end)}) "
        f"london=[{int(strat.london_session_start)},{int(strat.london_session_end)}) "
        f"pip_size={strat.pip_size} "
        f"box=[{strat.min_asia_box_pips},{strat.max_asia_box_pips}] "
        f"fakeout=[{strat.min_fakeout_pips},{strat.max_fakeout_pips}]",
        "",
        "Gate funnel (one row per M5 bar):",
        f"  bars_total            {counts.bars_total:>7}",
        f"  in_asia               {counts.in_asia:>7}  "
        f"({100 * counts.in_asia / max(1, counts.bars_total):.1f}%)",
        f"  in_london             {counts.in_london:>7}  "
        f"({100 * counts.in_london / max(1, counts.bars_total):.1f}%)",
        f"  box_ready (high+low)  {counts.box_ready:>7}",
        f"  box_size_in_range     {counts.box_size_ok:>7}",
        f"  fakeout_up_seen       {counts.fakeout_up_seen:>7}",
        f"  fakeout_down_seen     {counts.fakeout_down_seen:>7}",
        f"  atr_ready             {counts.atr_ready:>7}",
        f"  long_signal           {counts.long_signal:>7}",
        f"  short_signal          {counts.short_signal:>7}",
        "",
        f"per-bar CSV: {per_bar_path}",
    ]
    summary_text = "\n".join(lines) + "\n"
    summary_path.write_text(summary_text)
    print(summary_text)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
