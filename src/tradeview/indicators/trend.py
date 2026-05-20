"""Trend-strength indicators: Stochastic %K/%D, ADX.

`Stochastic` is multi-output (`%K` and `%D`); `value` returns `%K`,
`d_at(n)` returns the smoothed `%D`.

`ADX` exposes the smoothed directional strength as its single value;
`plus_di_at(n)` / `minus_di_at(n)` expose the directional indicators
used to compute it, for strategies that need them directly.
"""

from __future__ import annotations

from collections import deque

import polars as pl

from tradeview.data.types import Bar, Timeframe
from tradeview.indicators.base import Indicator, register_indicator

__all__ = ["ADX", "Stochastic"]


# ─── Stochastic ────────────────────────────────────────────────────────────


@register_indicator("stochastic")
class Stochastic(Indicator):
    """%K = (close - low_n) / (high_n - low_n) * 100, %D = SMA(%K, smooth)."""

    def __init__(
        self,
        *,
        timeframe: Timeframe,
        k_period: int = 14,
        d_smooth: int = 3,
    ) -> None:
        if k_period <= 0 or d_smooth <= 0:
            raise ValueError("Stochastic: k_period and d_smooth must be > 0")
        super().__init__(timeframe=timeframe)
        self.k_period = k_period
        self.d_smooth = d_smooth
        self._highs: deque[float] = deque(maxlen=k_period)
        self._lows: deque[float] = deque(maxlen=k_period)
        self._k_window: deque[float] = deque(maxlen=d_smooth)
        self._d_hist: list[float | None] = []

    def _compute_k(self, close: float) -> float | None:
        if len(self._highs) < self.k_period:
            return None
        highest = max(self._highs)
        lowest = min(self._lows)
        if highest == lowest:
            return 50.0  # convention when range is zero
        return (close - lowest) / (highest - lowest) * 100.0

    def update(self, bar: Bar) -> None:
        self._highs.append(bar.high)
        self._lows.append(bar.low)
        k = self._compute_k(bar.close)
        self._history.append(k)
        if k is None:
            self._d_hist.append(None)
            return
        self._k_window.append(k)
        if len(self._k_window) < self.d_smooth:
            self._d_hist.append(None)
        else:
            self._d_hist.append(sum(self._k_window) / self.d_smooth)

    def d_at(self, n: int = 0) -> float | None:
        if n < 0:
            raise ValueError("d_at: n must be >= 0")
        idx = -1 - n
        if -idx > len(self._d_hist):
            return None
        return self._d_hist[idx]

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        highs = bars["high"].to_list()
        lows = bars["low"].to_list()
        closes = bars["close"].to_list()
        out: list[float | None] = []
        for i in range(len(closes)):
            if i + 1 < self.k_period:
                out.append(None)
                continue
            window_high = max(highs[i - self.k_period + 1 : i + 1])
            window_low = min(lows[i - self.k_period + 1 : i + 1])
            if window_high == window_low:
                out.append(50.0)
                continue
            out.append((closes[i] - window_low) / (window_high - window_low) * 100.0)
        return pl.Series("stochastic_k", out, dtype=pl.Float64)


# ─── ADX ───────────────────────────────────────────────────────────────────


@register_indicator("adx")
class ADX(Indicator):
    """Wilder ADX. Implementation mirrors the classic 1978 formula:

    1. True Range and directional movements +DM, -DM per bar.
    2. Wilder-smoothed TR / +DM / -DM over `period`.
    3. +DI = 100 * +DM_smoothed / TR_smoothed,
       -DI = 100 * -DM_smoothed / TR_smoothed.
    4. DX = 100 * |+DI - -DI| / (+DI + -DI).
    5. ADX = Wilder-smoothed DX over `period`.
    """

    def __init__(self, *, timeframe: Timeframe, period: int = 14) -> None:
        if period <= 0:
            raise ValueError(f"ADX: period must be > 0, got {period}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self._prev_high: float | None = None
        self._prev_low: float | None = None
        self._prev_close: float | None = None
        # Seed buffers for the first `period` raw values.
        self._tr_seed: list[float] = []
        self._pdm_seed: list[float] = []
        self._mdm_seed: list[float] = []
        self._smoothed_tr: float | None = None
        self._smoothed_pdm: float | None = None
        self._smoothed_mdm: float | None = None
        # ADX is a second-level Wilder smoothing over DX.
        self._dx_seed: list[float] = []
        self._adx: float | None = None
        self._pdi_hist: list[float | None] = []
        self._mdi_hist: list[float | None] = []

    def update(self, bar: Bar) -> None:
        h, low, c = bar.high, bar.low, bar.close
        if self._prev_close is None:
            self._prev_high, self._prev_low, self._prev_close = h, low, c
            self._history.append(None)
            self._pdi_hist.append(None)
            self._mdi_hist.append(None)
            return
        assert self._prev_high is not None and self._prev_low is not None
        tr = max(h - low, abs(h - self._prev_close), abs(low - self._prev_close))
        up_move = h - self._prev_high
        down_move = self._prev_low - low
        pdm = up_move if (up_move > down_move and up_move > 0) else 0.0
        mdm = down_move if (down_move > up_move and down_move > 0) else 0.0
        self._prev_high, self._prev_low, self._prev_close = h, low, c

        # Stage 1: smooth TR / +DM / -DM.
        if self._smoothed_tr is None:
            self._tr_seed.append(tr)
            self._pdm_seed.append(pdm)
            self._mdm_seed.append(mdm)
            if len(self._tr_seed) < self.period:
                self._history.append(None)
                self._pdi_hist.append(None)
                self._mdi_hist.append(None)
                return
            self._smoothed_tr = sum(self._tr_seed)
            self._smoothed_pdm = sum(self._pdm_seed)
            self._smoothed_mdm = sum(self._mdm_seed)
        else:
            assert self._smoothed_pdm is not None and self._smoothed_mdm is not None
            self._smoothed_tr = self._smoothed_tr - self._smoothed_tr / self.period + tr
            self._smoothed_pdm = self._smoothed_pdm - self._smoothed_pdm / self.period + pdm
            self._smoothed_mdm = self._smoothed_mdm - self._smoothed_mdm / self.period + mdm

        if self._smoothed_tr == 0:
            pdi = 0.0
            mdi = 0.0
        else:
            assert self._smoothed_pdm is not None and self._smoothed_mdm is not None
            pdi = 100.0 * self._smoothed_pdm / self._smoothed_tr
            mdi = 100.0 * self._smoothed_mdm / self._smoothed_tr
        self._pdi_hist.append(pdi)
        self._mdi_hist.append(mdi)
        dx = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0

        # Stage 2: smooth DX into ADX.
        if self._adx is None:
            self._dx_seed.append(dx)
            if len(self._dx_seed) < self.period:
                self._history.append(None)
                return
            self._adx = sum(self._dx_seed) / self.period
            self._history.append(self._adx)
            return
        self._adx = (self._adx * (self.period - 1) + dx) / self.period
        self._history.append(self._adx)

    def plus_di_at(self, n: int = 0) -> float | None:
        if n < 0:
            raise ValueError("plus_di_at: n must be >= 0")
        idx = -1 - n
        if -idx > len(self._pdi_hist):
            return None
        return self._pdi_hist[idx]

    def minus_di_at(self, n: int = 0) -> float | None:
        if n < 0:
            raise ValueError("minus_di_at: n must be >= 0")
        idx = -1 - n
        if -idx > len(self._mdi_hist):
            return None
        return self._mdi_hist[idx]

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:  # noqa: PLR0915
        # Reproduce update() in a single pass over the DataFrame.
        # We don't reuse the live state to keep batch_compute pure.
        highs = bars["high"].to_list()
        lows = bars["low"].to_list()
        closes = bars["close"].to_list()
        out: list[float | None] = []
        prev_h: float | None = None
        prev_low: float | None = None
        prev_c: float | None = None
        tr_seed: list[float] = []
        pdm_seed: list[float] = []
        mdm_seed: list[float] = []
        s_tr: float | None = None
        s_pdm: float | None = None
        s_mdm: float | None = None
        dx_seed: list[float] = []
        adx: float | None = None
        for h, low, c in zip(highs, lows, closes, strict=True):
            if prev_c is None:
                prev_h, prev_low, prev_c = h, low, c
                out.append(None)
                continue
            assert prev_h is not None and prev_low is not None
            tr = max(h - low, abs(h - prev_c), abs(low - prev_c))
            up_move = h - prev_h
            down_move = prev_low - low
            pdm = up_move if (up_move > down_move and up_move > 0) else 0.0
            mdm = down_move if (down_move > up_move and down_move > 0) else 0.0
            prev_h, prev_low, prev_c = h, low, c

            if s_tr is None:
                tr_seed.append(tr)
                pdm_seed.append(pdm)
                mdm_seed.append(mdm)
                if len(tr_seed) < self.period:
                    out.append(None)
                    continue
                s_tr = sum(tr_seed)
                s_pdm = sum(pdm_seed)
                s_mdm = sum(mdm_seed)
            else:
                assert s_pdm is not None and s_mdm is not None
                s_tr = s_tr - s_tr / self.period + tr
                s_pdm = s_pdm - s_pdm / self.period + pdm
                s_mdm = s_mdm - s_mdm / self.period + mdm

            if s_tr == 0:
                pdi = mdi = 0.0
            else:
                assert s_pdm is not None and s_mdm is not None
                pdi = 100.0 * s_pdm / s_tr
                mdi = 100.0 * s_mdm / s_tr
            dx = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0

            if adx is None:
                dx_seed.append(dx)
                if len(dx_seed) < self.period:
                    out.append(None)
                    continue
                adx = sum(dx_seed) / self.period
                out.append(adx)
                continue
            adx = (adx * (self.period - 1) + dx) / self.period
            out.append(adx)
        return pl.Series("adx", out, dtype=pl.Float64)
