"""Volatility / range indicators: Bollinger Bands, ATR.

Bollinger Bands is multi-output (upper/middle/lower). The single-output
`value` returns the middle (SMA); upper and lower are exposed via
`upper_at(n)` / `lower_at(n)` so a strategy keeps O(1) access to either
band at any historical offset.

ATR uses Wilder smoothing on True Range, matching the same convention
RSI uses.
"""

from __future__ import annotations

import math
from collections import deque

import polars as pl

from tradeview.data.types import Bar, Timeframe
from tradeview.indicators.base import Indicator, register_indicator

__all__ = ["ATR", "BollingerBands"]


# ─── Bollinger Bands ───────────────────────────────────────────────────────


@register_indicator("bollinger")
class BollingerBands(Indicator):
    """Middle = SMA(period), upper/lower = middle ± k * sample_stddev.

    `value` / `value_at(n)` return the middle band.
    `upper_at(n)` and `lower_at(n)` return the corresponding band.

    Note on stdev convention: this implementation uses **sample** standard
    deviation (divisor `N-1`), following the TA-Lib convention. Bollinger's
    original 1980 paper uses **population** standard deviation (divisor
    `N`), so values may differ from non-TA-Lib implementations by
    `~0.1 %` on the band width — see `docs/phase-3-validation.md` §1 for
    the empirical drift over 16 k NQ M5 bars.
    """

    PANE = "main"

    def __init__(
        self,
        *,
        timeframe: Timeframe,
        period: int = 20,
        k: float = 2.0,
    ) -> None:
        if period <= 1:
            raise ValueError(f"BollingerBands: period must be > 1, got {period}")
        if k <= 0:
            raise ValueError(f"BollingerBands: k must be > 0, got {k}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self.k = k
        self._window: deque[float] = deque(maxlen=period)
        self._upper_hist: list[float | None] = []
        self._lower_hist: list[float | None] = []

    def _compute_stats(self) -> tuple[float, float]:
        mean = sum(self._window) / self.period
        var = sum((x - mean) ** 2 for x in self._window) / (self.period - 1)
        std = math.sqrt(var)
        return mean, std

    def update(self, bar: Bar) -> None:
        self._window.append(bar.close)
        if len(self._window) < self.period:
            self._history.append(None)
            self._upper_hist.append(None)
            self._lower_hist.append(None)
            return
        mean, std = self._compute_stats()
        self._history.append(mean)
        self._upper_hist.append(mean + self.k * std)
        self._lower_hist.append(mean - self.k * std)

    def upper_at(self, n: int = 0) -> float | None:
        if n < 0:
            raise ValueError("upper_at: n must be >= 0")
        idx = -1 - n
        if -idx > len(self._upper_hist):
            return None
        return self._upper_hist[idx]

    def lower_at(self, n: int = 0) -> float | None:
        if n < 0:
            raise ValueError("lower_at: n must be >= 0")
        idx = -1 - n
        if -idx > len(self._lower_hist):
            return None
        return self._lower_hist[idx]

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        closes = bars["close"].to_list()
        out: list[float | None] = []
        for i in range(len(closes)):
            if i + 1 < self.period:
                out.append(None)
                continue
            window = closes[i - self.period + 1 : i + 1]
            mean = sum(window) / self.period
            out.append(mean)
        return pl.Series("bollinger_middle", out, dtype=pl.Float64)


# ─── ATR (Wilder) ──────────────────────────────────────────────────────────


@register_indicator("atr")
class ATR(Indicator):
    """Average True Range, Wilder-smoothed.

    TR_t = max(high - low,
               |high - prev_close|,
               |low - prev_close|).
    ATR_t = ((period - 1) * ATR_{t-1} + TR_t) / period, seeded with the
    SMA of the first `period` TR values.

    Note on seed convention: bar 0 contributes a pseudo-TR of
    `high - low` (no `prev_close` available yet), and the Wilder seed
    averages `TR[0..period-1]`. Wilder's original 1978 definition skips
    bar 0 and seeds from `TR[1..period]`. The resulting ATR difference is
    bounded and decays within ~50 bars; see `docs/phase-3-validation.md`
    §1 for the empirical decay profile over 16 k NQ M5 bars.
    """

    def __init__(self, *, timeframe: Timeframe, period: int = 14) -> None:
        if period <= 0:
            raise ValueError(f"ATR: period must be > 0, got {period}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self._prev_close: float | None = None
        self._tr_seed: list[float] = []
        self._atr: float | None = None

    def _true_range(self, bar: Bar) -> float:
        if self._prev_close is None:
            return bar.high - bar.low
        return max(
            bar.high - bar.low,
            abs(bar.high - self._prev_close),
            abs(bar.low - self._prev_close),
        )

    def update(self, bar: Bar) -> None:
        tr = self._true_range(bar)
        self._prev_close = bar.close
        if self._atr is None:
            self._tr_seed.append(tr)
            if len(self._tr_seed) < self.period:
                self._history.append(None)
                return
            self._atr = sum(self._tr_seed) / self.period
            self._history.append(self._atr)
            return
        self._atr = (self._atr * (self.period - 1) + tr) / self.period
        self._history.append(self._atr)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        highs = bars["high"].to_list()
        lows = bars["low"].to_list()
        closes = bars["close"].to_list()
        out: list[float | None] = []
        prev_close: float | None = None
        tr_seed: list[float] = []
        atr: float | None = None
        for h, low, c in zip(highs, lows, closes, strict=True):
            if prev_close is None:
                tr = h - low
            else:
                tr = max(h - low, abs(h - prev_close), abs(low - prev_close))
            prev_close = c
            if atr is None:
                tr_seed.append(tr)
                if len(tr_seed) < self.period:
                    out.append(None)
                    continue
                atr = sum(tr_seed) / self.period
                out.append(atr)
                continue
            atr = (atr * (self.period - 1) + tr) / self.period
            out.append(atr)
        return pl.Series("atr", out, dtype=pl.Float64)
