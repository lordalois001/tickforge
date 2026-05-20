"""Oscillator indicators: RSI (Wilder), MACD (histogram).

RSI is the classic Wilder smoothing variant (NOT a simple-MA over gains
and losses). The first non-None output is at bar `period`, computed as
the SMA of the first `period` gains / losses; subsequent values use
recursive smoothing with weight `1/period`.

MACD here exposes only the **histogram** (`macd_line - signal_line`).
The full triple-output API (macd / signal / histogram with separate
`value_at` series) is a Phase-3-follow-up if anyone wants it; for now
the histogram is the most actionable single signal a strategy keys
off — and EMA(12)/EMA(26) are available as standalone indicators
already for anyone who wants the raw lines.
"""

from __future__ import annotations

from collections import deque

import polars as pl

from tradeview.data.types import Bar, Timeframe
from tradeview.indicators.base import Indicator, register_indicator
from tradeview.indicators.moving_averages import EMA

__all__ = ["MACD", "RSI"]


# ─── RSI (Wilder smoothing) ────────────────────────────────────────────────


@register_indicator("rsi")
class RSI(Indicator):
    """Relative Strength Index with Wilder smoothing."""

    def __init__(self, *, timeframe: Timeframe, period: int = 14) -> None:
        if period <= 0:
            raise ValueError(f"RSI: period must be > 0, got {period}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self._prev_close: float | None = None
        # Seed buffers: first `period` gain / loss values.
        self._seed_gains: list[float] = []
        self._seed_losses: list[float] = []
        # Post-seed running averages.
        self._avg_gain: float | None = None
        self._avg_loss: float | None = None

    def _emit(self, avg_gain: float, avg_loss: float) -> float:
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100.0 - 100.0 / (1.0 + rs)

    def update(self, bar: Bar) -> None:
        c = bar.close
        if self._prev_close is None:
            self._prev_close = c
            self._history.append(None)
            return
        change = c - self._prev_close
        self._prev_close = c
        gain = max(change, 0.0)
        loss = max(-change, 0.0)

        if self._avg_gain is None:
            self._seed_gains.append(gain)
            self._seed_losses.append(loss)
            if len(self._seed_gains) < self.period:
                self._history.append(None)
                return
            # Seed: SMA of the first `period` gain/loss pairs.
            self._avg_gain = sum(self._seed_gains) / self.period
            self._avg_loss = sum(self._seed_losses) / self.period
            self._history.append(self._emit(self._avg_gain, self._avg_loss))
            return

        # Wilder smoothing: new_avg = ((period-1)*prev + current) / period
        assert self._avg_loss is not None
        self._avg_gain = (self._avg_gain * (self.period - 1) + gain) / self.period
        self._avg_loss = (self._avg_loss * (self.period - 1) + loss) / self.period
        self._history.append(self._emit(self._avg_gain, self._avg_loss))

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        closes = bars["close"].to_list()
        out: list[float | None] = []
        seed_gains: list[float] = []
        seed_losses: list[float] = []
        avg_gain: float | None = None
        avg_loss: float | None = None
        prev_close: float | None = None
        for c in closes:
            if prev_close is None:
                prev_close = c
                out.append(None)
                continue
            change = c - prev_close
            prev_close = c
            gain = max(change, 0.0)
            loss = max(-change, 0.0)
            if avg_gain is None:
                seed_gains.append(gain)
                seed_losses.append(loss)
                if len(seed_gains) < self.period:
                    out.append(None)
                    continue
                avg_gain = sum(seed_gains) / self.period
                avg_loss = sum(seed_losses) / self.period
                out.append(self._emit(avg_gain, avg_loss))
                continue
            assert avg_loss is not None
            avg_gain = (avg_gain * (self.period - 1) + gain) / self.period
            avg_loss = (avg_loss * (self.period - 1) + loss) / self.period
            out.append(self._emit(avg_gain, avg_loss))
        return pl.Series("rsi", out, dtype=pl.Float64)


# ─── MACD (histogram) ──────────────────────────────────────────────────────


@register_indicator("macd")
class MACD(Indicator):
    """MACD histogram = (EMA(fast) - EMA(slow)) - signal_EMA(macd_line).

    Default fast=12, slow=26, signal=9. `value` is the histogram. Strategy
    code wanting the raw MACD line can use two EMA indicators
    (`ctx.indicator("ema", period=12)` etc.) directly.
    """

    def __init__(
        self,
        *,
        timeframe: Timeframe,
        fast: int = 12,
        slow: int = 26,
        signal: int = 9,
    ) -> None:
        if fast <= 0 or slow <= 0 or signal <= 0:
            raise ValueError("MACD: fast/slow/signal must all be > 0")
        if fast >= slow:
            raise ValueError(f"MACD: fast ({fast}) must be < slow ({slow})")
        super().__init__(timeframe=timeframe)
        self.fast = fast
        self.slow = slow
        self.signal = signal
        self._fast_ema = EMA(timeframe=timeframe, period=fast)
        self._slow_ema = EMA(timeframe=timeframe, period=slow)
        # Signal EMA fed by the macd_line. We seed it the same way EMA does
        # but over macd_line values; reuse an EMA instance over a synthetic
        # bar-like wrapper would couple too tightly, so we inline the math.
        self._signal_alpha = 2.0 / (signal + 1)
        self._macd_buf: deque[float] = deque(maxlen=signal)
        self._signal_ema: float | None = None

    def update(self, bar: Bar) -> None:
        self._fast_ema.update(bar)
        self._slow_ema.update(bar)
        fast_v = self._fast_ema.value
        slow_v = self._slow_ema.value
        if fast_v is None or slow_v is None:
            self._history.append(None)
            return
        macd_line = fast_v - slow_v
        # Seed signal EMA with SMA of first `signal` macd_line values.
        if self._signal_ema is None:
            self._macd_buf.append(macd_line)
            if len(self._macd_buf) < self.signal:
                self._history.append(None)
                return
            self._signal_ema = sum(self._macd_buf) / self.signal
            self._history.append(macd_line - self._signal_ema)
            return
        self._signal_ema = (
            self._signal_alpha * macd_line + (1 - self._signal_alpha) * self._signal_ema
        )
        self._history.append(macd_line - self._signal_ema)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        fast_series = self._fast_ema.batch_compute(bars).to_list()
        slow_series = self._slow_ema.batch_compute(bars).to_list()
        out: list[float | None] = []
        signal_ema: float | None = None
        macd_buf: list[float] = []
        for f, s in zip(fast_series, slow_series, strict=True):
            if f is None or s is None:
                out.append(None)
                continue
            macd_line = f - s
            if signal_ema is None:
                macd_buf.append(macd_line)
                if len(macd_buf) < self.signal:
                    out.append(None)
                    continue
                signal_ema = sum(macd_buf) / self.signal
                out.append(macd_line - signal_ema)
                continue
            signal_ema = self._signal_alpha * macd_line + (1 - self._signal_alpha) * signal_ema
            out.append(macd_line - signal_ema)
        return pl.Series("macd", out, dtype=pl.Float64)
