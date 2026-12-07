"""Asia-range fakeout fader.

Fades failed breaks of the Asia-session range during the London session.
Originally written for Forex (pip_size=0.0001) — ported to the real
TradeView strategy API and made instrument-agnostic. The default
``pip_size = 1.0`` is the NQ-point size; for MNQ/NQ use 1.0, for
EUR_USD set it to 0.0001 from the GUI/optimizer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar

from tradeview.backtest.types import OrderSide
from tradeview.data.types import Timeframe
from tradeview.optimization.params import FloatParam, IntParam
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

if TYPE_CHECKING:
    from tradeview.data.types import Bar


class AsiaFakeout(Strategy):
    """Fade failed breaks of the Asia range during the London session."""

    name: ClassVar[str] = "Asia Fakeout"
    description: ClassVar[str] = "Fades failed Asia-range breakouts during London hours."
    version: ClassVar[str] = "1.0.1"
    timeframes: ClassVar[Sequence[Timeframe]] = (Timeframe.M5,)

    # Session windows are minutes after midnight in UTC (bar times are UTC).
    asia_session_start = IntParam(default=0, low=0, high=1439, step=15)
    asia_session_end = IntParam(default=360, low=0, high=1439, step=15)
    london_session_start = IntParam(default=420, low=0, high=1439, step=15)
    london_session_end = IntParam(default=660, low=0, high=1439, step=15)

    min_asia_box_pips = FloatParam(default=10.0, low=1.0, high=500.0, step=1.0)
    max_asia_box_pips = FloatParam(default=60.0, low=5.0, high=2000.0, step=1.0)
    min_fakeout_pips = FloatParam(default=2.0, low=0.5, high=200.0, step=0.5)
    max_fakeout_pips = FloatParam(default=25.0, low=1.0, high=500.0, step=0.5)

    atr_period = IntParam(default=14, low=5, high=50, step=1)
    atr_multiplier = FloatParam(default=1.5, low=0.5, high=5.0, step=0.1)
    rr_ratio = FloatParam(default=2.0, low=0.5, high=5.0, step=0.1)

    # `pip_size` is the unit a single "pip" represents in the symbol's
    # price. Default 1.0 = one NQ/MNQ point. For EUR_USD set to 0.0001.
    pip_size = FloatParam(default=1.0, low=0.00001, high=10.0, step=0.00001)

    def on_start(self, ctx: StrategyContext) -> None:
        self._reset_session_state(None)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # Assign a candle to a session by its open time; ctx.now is its close.
        now = bar.time
        session_id = self._session_id(now)
        if session_id != self.session_id:
            self._reset_session_state(session_id)

        minute = self._minute_of_day(now)
        in_asia = self._in_session(minute, self.asia_session_start, self.asia_session_end)
        in_london = self._in_session(minute, self.london_session_start, self.london_session_end)

        if in_asia:
            self._update_asia_box(bar)
            return

        if self.asia_high is None or self.asia_low is None:
            return

        asia_box_pips = self._price_to_pips(self.asia_high - self.asia_low)
        if asia_box_pips < self.min_asia_box_pips or asia_box_pips > self.max_asia_box_pips:
            return

        previous_fakeout_side = self.last_fakeout_side
        self._update_fakeout_state(bar)

        if self.traded_this_session or not in_london or not ctx.position().is_flat():
            return

        atr = ctx.indicator("atr", period=self.atr_period).value
        if atr is None:
            return

        if (
            previous_fakeout_side == "up"
            and self.furthest_fakeout_high is not None
            and self._closed_back_inside(bar.close)
        ):
            fakeout_pips = self._price_to_pips(self.furthest_fakeout_high - self.asia_high)
            if self._fakeout_size_allowed(fakeout_pips):
                self._enter_short(ctx, bar.close, atr)
        elif (
            previous_fakeout_side == "down"
            and self.furthest_fakeout_low is not None
            and self._closed_back_inside(bar.close)
        ):
            fakeout_pips = self._price_to_pips(self.asia_low - self.furthest_fakeout_low)
            if self._fakeout_size_allowed(fakeout_pips):
                self._enter_long(ctx, bar.close, atr)

    def _reset_session_state(self, session_id: date | None) -> None:
        self.session_id = session_id
        self.asia_high: float | None = None
        self.asia_low: float | None = None
        self.upside_fakeout = False
        self.downside_fakeout = False
        self.furthest_fakeout_high: float | None = None
        self.furthest_fakeout_low: float | None = None
        self.last_fakeout_side: str | None = None
        self.traded_this_session = False

    def _update_asia_box(self, bar: Bar) -> None:
        self.asia_high = bar.high if self.asia_high is None else max(self.asia_high, bar.high)
        self.asia_low = bar.low if self.asia_low is None else min(self.asia_low, bar.low)

    def _update_fakeout_state(self, bar: Bar) -> None:
        assert self.asia_high is not None and self.asia_low is not None
        if bar.high > self.asia_high:
            self.upside_fakeout = True
            self.furthest_fakeout_high = (
                bar.high
                if self.furthest_fakeout_high is None
                else max(self.furthest_fakeout_high, bar.high)
            )
            self.last_fakeout_side = "up"

        if bar.low < self.asia_low:
            self.downside_fakeout = True
            self.furthest_fakeout_low = (
                bar.low
                if self.furthest_fakeout_low is None
                else min(self.furthest_fakeout_low, bar.low)
            )
            self.last_fakeout_side = "down"

    def _enter_long(self, ctx: StrategyContext, entry_price: float, atr: float) -> None:
        stop_price = entry_price - atr * self.atr_multiplier
        risk = entry_price - stop_price
        target_price = entry_price + risk * self.rr_ratio
        ctx.submit_bracket(
            side=OrderSide.BUY,
            qty=1,
            stop_price=stop_price,
            target_price=target_price,
        )
        self.traded_this_session = True
        ctx.log().info(
            "asia_fakeout_long",
            entry=entry_price,
            stop_price=stop_price,
            target_price=target_price,
            asia_high=self.asia_high,
            asia_low=self.asia_low,
            fakeout_low=self.furthest_fakeout_low,
        )

    def _enter_short(self, ctx: StrategyContext, entry_price: float, atr: float) -> None:
        stop_price = entry_price + atr * self.atr_multiplier
        risk = stop_price - entry_price
        target_price = entry_price - risk * self.rr_ratio
        ctx.submit_bracket(
            side=OrderSide.SELL,
            qty=1,
            stop_price=stop_price,
            target_price=target_price,
        )
        self.traded_this_session = True
        ctx.log().info(
            "asia_fakeout_short",
            entry=entry_price,
            stop_price=stop_price,
            target_price=target_price,
            asia_high=self.asia_high,
            asia_low=self.asia_low,
            fakeout_high=self.furthest_fakeout_high,
        )

    def _closed_back_inside(self, close: float) -> bool:
        assert self.asia_high is not None and self.asia_low is not None
        return self.asia_low <= close <= self.asia_high

    def _fakeout_size_allowed(self, fakeout_pips: float) -> bool:
        return self.min_fakeout_pips <= fakeout_pips <= self.max_fakeout_pips

    def _price_to_pips(self, distance: float) -> float:
        return distance / self.pip_size

    def _session_id(self, timestamp: datetime) -> date:
        minute = self._minute_of_day(timestamp)
        current_date = timestamp.date()
        if self.asia_session_start > self.asia_session_end and minute < self.asia_session_end:
            return current_date - timedelta(days=1)
        return current_date

    def _minute_of_day(self, timestamp: datetime) -> int:
        return timestamp.hour * 60 + timestamp.minute

    def _in_session(self, minute: int, start: int, end: int) -> bool:
        if start < end:
            return start <= minute < end
        if start > end:
            return minute >= start or minute < end
        return True
