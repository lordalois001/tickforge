"""Moving-average indicators: SMA, EMA, WMA.

All three operate on the `close` column. Each has hand-calculated unit
tests + a hypothesis property (e.g. SMA(period=1) == close prices) +
the mandatory batch-vs-incremental equivalence test.
"""

from __future__ import annotations

from collections import deque

import polars as pl

from tradeview.data.types import Bar, Timeframe
from tradeview.indicators.base import Indicator, register_indicator

__all__ = ["EMA", "SMA", "WMA"]


# ─── SMA ────────────────────────────────────────────────────────────────────


@register_indicator("sma")
class SMA(Indicator):
    """Simple Moving Average over the last `period` closes."""

    PANE = "main"

    def __init__(self, *, timeframe: Timeframe, period: int) -> None:
        if period <= 0:
            raise ValueError(f"SMA: period must be > 0, got {period}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self._window: deque[float] = deque(maxlen=period)
        self._sum: float = 0.0

    def update(self, bar: Bar) -> None:
        if len(self._window) == self.period:
            self._sum -= self._window[0]
        self._window.append(bar.close)
        self._sum += bar.close
        if len(self._window) < self.period:
            self._history.append(None)
        else:
            self._history.append(self._sum / self.period)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        return bars["close"].rolling_mean(window_size=self.period).alias("sma")


# ─── EMA ────────────────────────────────────────────────────────────────────


@register_indicator("ema")
class EMA(Indicator):
    """Exponential Moving Average.

    Convention: the first `period`-1 outputs are `None`; the `period`-th
    output is the SMA of the first `period` closes (seed); subsequent
    outputs use the recursive update
    `ema_t = alpha * close_t + (1 - alpha) * ema_{t-1}` with
    `alpha = 2 / (period + 1)`.
    """

    PANE = "main"

    def __init__(self, *, timeframe: Timeframe, period: int) -> None:
        if period <= 0:
            raise ValueError(f"EMA: period must be > 0, got {period}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self.alpha = 2.0 / (period + 1)
        self._seed_buf: list[float] = []  # holds first `period` closes
        self._ema: float | None = None

    def update(self, bar: Bar) -> None:
        if self._ema is None:
            self._seed_buf.append(bar.close)
            if len(self._seed_buf) < self.period:
                self._history.append(None)
                return
            # Seed: SMA of first `period` closes
            self._ema = sum(self._seed_buf) / self.period
            self._history.append(self._ema)
            return
        self._ema = self.alpha * bar.close + (1 - self.alpha) * self._ema
        self._history.append(self._ema)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        closes = bars["close"].to_list()
        out: list[float | None] = []
        ema: float | None = None
        for i, c in enumerate(closes):
            if i + 1 < self.period:
                out.append(None)
            elif i + 1 == self.period:
                ema = sum(closes[: self.period]) / self.period
                out.append(ema)
            else:
                assert ema is not None
                ema = self.alpha * c + (1 - self.alpha) * ema
                out.append(ema)
        return pl.Series("ema", out, dtype=pl.Float64)


# ─── WMA ────────────────────────────────────────────────────────────────────


@register_indicator("wma")
class WMA(Indicator):
    """Weighted Moving Average — linear weights 1..period.

    `wma_t = sum(close_{t-period+i} * i for i in 1..period) / sum(1..period)`.
    """

    PANE = "main"

    def __init__(self, *, timeframe: Timeframe, period: int) -> None:
        if period <= 0:
            raise ValueError(f"WMA: period must be > 0, got {period}")
        super().__init__(timeframe=timeframe)
        self.period = period
        self._window: deque[float] = deque(maxlen=period)
        self._weights = list(range(1, period + 1))
        self._weight_sum = sum(self._weights)

    def update(self, bar: Bar) -> None:
        self._window.append(bar.close)
        if len(self._window) < self.period:
            self._history.append(None)
            return
        weighted = sum(c * w for c, w in zip(self._window, self._weights, strict=True))
        self._history.append(weighted / self._weight_sum)

    def batch_compute(self, bars: pl.DataFrame) -> pl.Series:
        closes = bars["close"].to_list()
        out: list[float | None] = []
        for i in range(len(closes)):
            if i + 1 < self.period:
                out.append(None)
                continue
            window = closes[i - self.period + 1 : i + 1]
            weighted = sum(c * w for c, w in zip(window, self._weights, strict=True))
            out.append(weighted / self._weight_sum)
        return pl.Series("wma", out, dtype=pl.Float64)
