"""Look-ahead property test for `ctx.modify_sl` / `ctx.modify_tp`.

The conservative-modify invariant (per CLAUDE.md → Strategy-Lifecycle):
a modify called from ``on_bar_update`` during the iteration over 1s bar
*N* must not affect matching of bar *N*. The matched fill of the
modified bracket child can only come from bar *N+1* or later.

The mechanism: ``ctx.modify_*`` calls ``broker.modify_bracket_child`` with
``time=ctx.now``, where ``ctx.now`` at intra-bar update time equals
``s1[N].time + 1s == s1[N+1].time``. The engine's matcher-eligibility
filter (``order.time <= s1_bar.time``) then includes the child for
matching against bar *N+1* but excludes it from bar *N*.

Hypothesis generates random 1s OHLC sequences; a probe strategy opens a
bracket, then on every intra-bar update sets the SL to a "would-trigger
immediately" value (the current forming close). The test walks the
event log and asserts that for every recorded modify, the matching SL
fill — if any — has ``fill.time >= modify_event.time``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tickforge.backtest.engine import BacktestEngine
from tickforge.backtest.event_log import EventType
from tickforge.backtest.types import OrderSide
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


def _bars_from_closes(closes: list[float]) -> list[Bar]:
    t0 = datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC)
    bars: list[Bar] = []
    prev_close = closes[0]
    for i, c in enumerate(closes):
        open_ = prev_close
        high = max(open_, c) + 0.25
        low = min(open_, c) - 0.25
        bars.append(
            Bar(
                time=t0 + timedelta(seconds=i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=open_,
                high=high,
                low=low,
                close=c,
                volume=10.0,
                tick_count=5,
            )
        )
        prev_close = c
    return bars


class _ModifyProbe(Strategy):
    """Opens a long bracket on the first M1 close, then on every intra-bar
    forming-update raises the SL to a value that would trigger immediately
    if look-ahead were broken. Records each modify call site.
    """

    version = "0.1.0"
    timeframes = (Timeframe.M1,)
    uses_bar_updates = True

    def __init__(self) -> None:
        super().__init__()
        self.parent_id: int | None = None
        # (modify_ctx_now, attempted_new_sl)
        self.modify_log: list[tuple[datetime, float]] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if self.parent_id is None:
            # 5-unit-wide bracket around current close.
            self.parent_id = ctx.submit_bracket(
                side=OrderSide.BUY,
                qty=1,
                stop_price=bar.close - 5.0,
                target_price=bar.close + 20.0,
            )

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        if is_closed or self.parent_id is None:
            return
        # Pull the current SL — only modify when it's still active.
        try:
            # SL value that would trigger on THIS bar if matched against
            # the current 1s — slightly above the forming close so a
            # broken matcher could fire a fill in the same 1s bar.
            new_sl = forming_bar.close + 0.01
            ctx.modify_sl(self.parent_id, new_sl=new_sl)
            self.modify_log.append((ctx.now, new_sl))
        except ValueError:
            # Child already FILLED / CANCELLED — happens after a legitimate
            # next-bar fill; expected, not a violation.
            pass


@settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    seed_price=st.floats(min_value=50.0, max_value=500.0),
    deltas=st.lists(
        st.floats(min_value=-1.0, max_value=1.0),
        min_size=70,  # need at least 1 M1 close + a few intra-bar updates
        max_size=200,
    ),
)
def test_modify_never_fills_in_same_1s_bar_as_the_modify(
    seed_price: float, deltas: list[float]
) -> None:
    closes: list[float] = []
    price = seed_price
    for delta in deltas:
        price = max(0.01, price + delta)
        closes.append(price)

    bars = _bars_from_closes(closes)
    probe = _ModifyProbe()
    result = BacktestEngine().run_with_bars(strategy=probe, bars=bars, symbol_info=_info())

    # Pull every modify event and every fill from the event log; assert
    # the invariant per child_id.
    modify_events = [e for e in result.event_log if e.type is EventType.ORDER_SL_TP_UPDATED]
    fill_events = [e for e in result.event_log if e.type is EventType.ORDER_FILLED]
    fills_by_order: dict[int, datetime] = {}
    for e in fill_events:
        fills_by_order[int(e.data["order_id"])] = e.time

    assert modify_events, "probe should have produced at least one modify event"

    for e in modify_events:
        child_id = int(e.data["child_id"])
        fill_time = fills_by_order.get(child_id)
        if fill_time is None:
            continue  # never filled — vacuously satisfies the invariant
        # The invariant: a modify at ctx.now=T can only result in fills
        # at the next 1s bar or later, i.e. fill.time >= T.
        assert fill_time >= e.time, (
            f"look-ahead: child {child_id} filled at {fill_time}, "
            f"BEFORE modify ctx.now={e.time}. closes head: {closes[:10]}"
        )
