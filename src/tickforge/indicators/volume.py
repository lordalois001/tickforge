"""Volume-based indicators: VWAP (session-cumulative), OBV.

Both indicators output `None` when `bar.volume is None` (Dukascopy
case) — the contract is "we don't fabricate volume". Strategies on
volume-free data should choose price-only indicators instead.

VWAP here is **session-cumulative** since the engine's first bar in a
run (no session-reset support yet). Calendar / session boundaries are
a Phase-3-follow-up if needed.

OBV (On-Balance Volume) is a directional cumulative volume: `+vol`
when close rises, `-vol` when it falls, `0` when unchanged.
"""

from __future__ import annotations

import polars as pl

from tickforge.data.types import Bar, Timeframe
from tickforge.indicators.base import Indicator, register_indicator

__all__ = ["OBV", "VWAP"]


# ─── VWAP ──────────────────────────────────────────────────────────────────


@register_indicator("vwap")
class VWAP(Indicator):
    """Cumulative VWAP: `Σ(close * volume) / Σ(volume)` since run start.

    Emits None whenever any bar in the cumulative window had None
    volume — once tainted, the sum can't be made honest until the next
    session reset (not implemented in Phase 3).
    """

    PANE = "main"

    def __init__(self, *, timeframe: Timeframe) -> None:
        super().__init__(timeframe=timeframe)
        self._sum_pv: float = 0.0
        self._sum_v: float = 0.0
        self._tainted: bool = False

    def update(self, bar: Bar) -> None:
        if bar.volume is None or self._tainted:
            self._tainted = True
            self._history.append(None)
            return
        self._sum_pv += bar.close * bar.volume
        self._sum_v += bar.volume
        if self._sum_v == 0:
            self._history.append(None)
        else:
            self._history.append(self._sum_pv / self._sum_v)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        closes = bars["close"].to_list()
        vols = bars["volume"].to_list()
        out: list[float | None] = []
        sum_pv = 0.0
        sum_v = 0.0
        tainted = False
        for c, v in zip(closes, vols, strict=True):
            if v is None or tainted:
                tainted = True
                out.append(None)
                continue
            sum_pv += c * v
            sum_v += v
            out.append(sum_pv / sum_v if sum_v > 0 else None)
        return pl.Series("vwap", out, dtype=pl.Float64)


# ─── OBV ───────────────────────────────────────────────────────────────────


@register_indicator("obv")
class OBV(Indicator):
    """On-Balance Volume.

    First bar starts at 0 (no comparison possible). Subsequent bars add
    `+vol` if close went up, `-vol` if down, 0 if unchanged. Emits None
    once any bar has None volume, with the same "tainted forever"
    convention as VWAP.
    """

    def __init__(self, *, timeframe: Timeframe) -> None:
        super().__init__(timeframe=timeframe)
        self._prev_close: float | None = None
        self._obv: float = 0.0
        self._tainted: bool = False

    def update(self, bar: Bar) -> None:
        if bar.volume is None or self._tainted:
            self._tainted = True
            self._history.append(None)
            return
        if self._prev_close is None:
            self._prev_close = bar.close
            self._history.append(self._obv)  # 0.0
            return
        if bar.close > self._prev_close:
            self._obv += bar.volume
        elif bar.close < self._prev_close:
            self._obv -= bar.volume
        # else: unchanged, no contribution
        self._prev_close = bar.close
        self._history.append(self._obv)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        closes = bars["close"].to_list()
        vols = bars["volume"].to_list()
        out: list[float | None] = []
        prev_close: float | None = None
        obv = 0.0
        tainted = False
        for c, v in zip(closes, vols, strict=True):
            if v is None or tainted:
                tainted = True
                out.append(None)
                continue
            if prev_close is None:
                prev_close = c
                out.append(0.0)
                continue
            if c > prev_close:
                obv += v
            elif c < prev_close:
                obv -= v
            prev_close = c
            out.append(obv)
        return pl.Series("obv", out, dtype=pl.Float64)
