"""Hand-crafted backtest scenarios with hard-coded expected outcomes.

These are the regression-protection suite — every fill price, cash value,
and trade count is verified against a known answer. Any future change that
silently moves any of these values will fire the relevant scenario.

Each scenario uses a `ScriptedStrategy` that executes a callable per
`on_bar` invocation (indexed by callback count). The bar sequences are
deliberately tiny so the expected values can be computed by hand and read
inline in the test.

ES contract assumed: tick_size=0.25, tick_value=12.50 → point_value=50.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from tradeview.backtest.commission import PerContract
from tradeview.backtest.engine import BacktestEngine
from tradeview.backtest.slippage import FixedTickSlippage
from tradeview.backtest.types import OrderSide, OrderType
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,  # → point_value 50
    )


def _bar(
    t: datetime,
    *,
    o: float,
    h: float,
    low: float,
    c: float,
    v: float | None = 100.0,
) -> Bar:
    return Bar(
        time=t,
        symbol="ES",
        timeframe=Timeframe.S1,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
        tick_count=10,
    )


class _ScriptedStrategy(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def __init__(self, actions: list[Callable[[StrategyContext], None]] | None = None) -> None:
        self._actions = actions or []
        self._idx = 0

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if self._idx < len(self._actions):
            self._actions[self._idx](ctx)
        self._idx += 1


def _flat_minute_then(then: list[Bar], price: float = 100.0) -> list[Bar]:
    """60 seconds of flat bars at `price`, then the rest of the sequence.

    Used to set up an M1 close at t=60 so the strategy can act on it.
    """
    flat = [_bar(_t(i), o=price, h=price, low=price, c=price) for i in range(60)]
    return flat + then


# ─── Scenario 1: Market-Buy with fixed slippage ─────────────────────────────


def test_scenario_market_buy_with_slippage() -> None:
    """Strategy places a market buy on the first M1 close (callback fires at
    bar t=60 boundary). Order eligible from t=61 onwards. Bar t=61 opens
    101.0; slippage = 2 ticks = +0.5 → fill 101.5."""
    bars = _flat_minute_then(
        [
            # Bar at t=60 triggers M1 close; on_bar places the order.
            _bar(_t(60), o=100.0, h=100.5, low=99.5, c=100.0),
            # Bar at t=61: order eligible, fills at this bar's open + slippage.
            _bar(_t(61), o=101.0, h=102.0, low=100.5, c=101.5),
        ]
    )
    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([lambda ctx: ctx.buy(qty=1)]),
        bars=bars,
        symbol_info=_info(),
        slippage=FixedTickSlippage(2),
    )
    assert res.final_position.qty == 1
    # cash = 100_000 - commission (0 default) = 100_000
    # equity at last close = cash + unrealized = 100_000 + (101.5 - 101.5) * 1 * 50 = 100_000
    assert res.final_position.avg_entry_price == pytest.approx(101.5)
    assert res.final_cash == 100_000.0


# ─── Scenario 2: Limit-Buy gap-through, favourable fill at open ────────────


def test_scenario_limit_buy_gap_through() -> None:
    """Strategy submits a limit-buy at 101.0 on M1 close.
    Order eligible from t=61; that bar gaps down to open=99 → fill at 99 (better)."""
    bars = _flat_minute_then(
        [
            _bar(_t(60), o=100.0, h=100.5, low=99.5, c=100.0),
            _bar(_t(61), o=99.0, h=100.0, low=98.5, c=99.5),
        ]
    )
    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([lambda ctx: ctx.buy(qty=1, type_=OrderType.LIMIT, price=101.0)]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.qty == 1
    assert res.final_position.avg_entry_price == pytest.approx(99.0)


# ─── Scenario 3: Stop-Loss triggered intra-bar ─────────────────────────────


def test_scenario_stop_sell_triggered_intrabar() -> None:
    """Strategy: market-buy at t=60 → fills at t=61 open=100.
    Then at next M1 close (t=120) submits a stop-sell at 99.
    Bar at t=121 dips to low=98 → stop triggered, fill at 99."""
    bars = _flat_minute_then(
        [_bar(_t(60 + i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(60)]
        + [_bar(_t(120), o=100.0, h=100.0, low=99.5, c=100.0)]
        + [_bar(_t(121), o=100.0, h=100.5, low=98.0, c=99.0)]
    )

    def step0(ctx: StrategyContext) -> None:
        ctx.buy(qty=1)

    def step1(ctx: StrategyContext) -> None:
        ctx.sell(qty=1, type_=OrderType.STOP, price=99.0)

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0, step1]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.is_flat()
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.entry.price == pytest.approx(100.0)
    assert t.exit.price == pytest.approx(99.0)
    # PnL = (99-100)*1*50 = -50
    assert t.gross_pnl == pytest.approx(-50.0)
    assert res.final_cash == pytest.approx(99_950.0)


# ─── Scenario 4: Bracket Long → Take-Profit ────────────────────────────────


def test_scenario_bracket_long_target_hit() -> None:
    """Bracket: long market entry, SL at 99, TP at 102.
    After entry fill, next minute's bar reaches 102 → TP fills, SL cancelled."""
    bars = _flat_minute_then(
        [
            # t=60..120: bars staying around 100. Entry fills at t=61 open 100.
            _bar(_t(60 + i), o=100.0, h=100.5, low=99.5, c=100.0)
            for i in range(61)
        ]
        + [
            # At t=121, bar reaches 102 (TP hit)
            _bar(_t(121), o=100.5, h=102.5, low=100.5, c=102.0)
        ]
    )

    def step0(ctx: StrategyContext) -> None:
        ctx.submit_bracket(
            side=OrderSide.BUY,
            qty=1,
            entry_type=OrderType.MARKET,
            stop_price=99.0,
            target_price=102.0,
        )

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.is_flat()
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.entry.price == pytest.approx(100.0)
    assert t.exit.price == pytest.approx(102.0)
    assert t.gross_pnl == pytest.approx(100.0)


# ─── Scenario 5: Bracket Long → Stop-Loss ──────────────────────────────────


def test_scenario_bracket_long_stop_hit() -> None:
    """Bracket: long, SL=99, TP=102. Next bar dips to 98.5 → SL hit at 99."""
    bars = _flat_minute_then(
        [_bar(_t(60 + i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(61)]
        + [_bar(_t(121), o=99.5, h=99.5, low=98.5, c=99.0)]
    )

    def step0(ctx: StrategyContext) -> None:
        ctx.submit_bracket(
            side=OrderSide.BUY,
            qty=1,
            entry_type=OrderType.MARKET,
            stop_price=99.0,
            target_price=102.0,
        )

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.is_flat()
    assert len(res.trades) == 1
    assert res.trades[0].exit.price == pytest.approx(99.0)
    assert res.trades[0].gross_pnl == pytest.approx(-50.0)


# ─── Scenario 6: Bracket conflict — SL AND TP in same 1s bar → SL wins ────


def test_scenario_bracket_conflict_sl_wins() -> None:
    """A 1s bar reaches both 99 (SL) and 102 (TP). Per the semantics doc, the
    conservative choice is SL (worse outcome)."""
    bars = _flat_minute_then(
        [_bar(_t(60 + i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(61)]
        + [
            # Bar at t=121 has both extremes
            _bar(_t(121), o=100.0, h=102.5, low=98.5, c=100.0)
        ]
    )

    def step0(ctx: StrategyContext) -> None:
        ctx.submit_bracket(
            side=OrderSide.BUY,
            qty=1,
            entry_type=OrderType.MARKET,
            stop_price=99.0,
            target_price=102.0,
        )

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.is_flat()
    assert len(res.trades) == 1
    # Conservative: SL at 99, not TP at 102
    assert res.trades[0].exit.price == pytest.approx(99.0)
    assert res.trades[0].gross_pnl < 0


# ─── Scenario 7: Stop-Limit (two-stage) ────────────────────────────────────


def test_scenario_stop_limit_buy_two_stage() -> None:
    """Stop-Limit buy: stop=101, limit=101.5. Bar at t=61 has high=101.2 →
    stop triggers at 101, limit-half can fill at 101 (favourable open-style)."""
    bars = _flat_minute_then(
        [
            _bar(_t(60), o=100.0, h=100.5, low=99.5, c=100.0),
            _bar(_t(61), o=100.5, h=101.2, low=100.0, c=101.0),
        ]
    )

    def step0(ctx: StrategyContext) -> None:
        # Place a stop-limit by going through broker directly via place_order;
        # the StrategyContext.buy/sell doesn't support STOP_LIMIT in the minimal
        # Phase-2 API. Use broker for the test setup.
        ctx.broker.place_order(  # type: ignore[attr-defined]
            time=ctx.now,
            side=OrderSide.BUY,
            qty=1,
            type_=OrderType.STOP_LIMIT,
            stop_price=101.0,
            limit_price=101.5,
        )

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.qty == 1
    # Fill at 101 (stop trigger price, since limit at 101.5 was reachable)
    assert res.final_position.avg_entry_price == pytest.approx(101.0)


# ─── Scenario 8: Commission + Slippage compound ────────────────────────────


def test_scenario_commission_and_slippage_compound() -> None:
    """Buy 2 contracts. Commission = $2 per contract. Slippage = 1 tick = 0.25.
    Entry: market fill at bar.open=100 + 0.25 slip = 100.25. Commission =
    2*2 = $4. Exit: market sell at next M1 close → fills at open of bar
    after that. Exit slippage = -0.25 → fill at price - 0.25.

    Bars beyond t=120:
    - t=121 opens at 100.0 → entry fill 100.25 minus slip... wait, entry is
      buy → +slippage → 100.25.
    Then at second M1 close (t=120 → callback fires at t=120 → order placed
    at ctx.now=120 → eligible from t=120 onwards):
    Hmm — let me redo timing:
    - t=60 first M1 callback → place market buy. order.time=60.
    - t=61 (eligible bar.time >= 60): match. Open 100 + slip = 100.25.
    - t=120 second M1 callback → place market sell. order.time=120.
    - t=121: match against this bar. Open 100 - slip = 99.75. PnL =
      (99.75-100.25)*2*50 = -50.
    Commission total = 4 (entry) + 4 (exit) = 8.
    Final cash = 100_000 - 50 - 8 = 99_942.
    """
    pre = [_bar(_t(i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(60)]
    mid = [_bar(_t(60 + i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(60)]
    post = [
        _bar(_t(120), o=100.0, h=100.5, low=99.5, c=100.0),
        _bar(_t(121), o=100.0, h=100.5, low=99.5, c=100.0),
    ]
    bars = pre + mid + post

    def step0(ctx: StrategyContext) -> None:
        ctx.buy(qty=2)

    def step1(ctx: StrategyContext) -> None:
        ctx.sell(qty=2)

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0, step1]),
        bars=bars,
        symbol_info=_info(),
        slippage=FixedTickSlippage(1),
        commission=PerContract(rate=2.0),
    )
    assert res.final_position.is_flat()
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.entry.price == pytest.approx(100.25)
    assert t.exit.price == pytest.approx(99.75)
    assert t.gross_pnl == pytest.approx(-50.0)
    assert res.final_cash == pytest.approx(100_000.0 - 50.0 - 8.0)


# ─── Scenario 9: Short position with profit ────────────────────────────────


def test_scenario_short_with_profit() -> None:
    """Sell 1 at first M1 close, buy back at second M1 close. Market gaps
    down between → profit."""
    bars = (
        [_bar(_t(i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(60)]
        + [_bar(_t(60 + i), o=95.0, h=95.5, low=94.5, c=95.0) for i in range(60)]
        + [
            _bar(_t(120), o=95.0, h=95.5, low=94.5, c=95.0),
            _bar(_t(121), o=90.0, h=90.5, low=89.5, c=90.0),
        ]
    )

    def step0(ctx: StrategyContext) -> None:
        ctx.sell(qty=1)

    def step1(ctx: StrategyContext) -> None:
        ctx.buy(qty=1)

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0, step1]),
        bars=bars,
        symbol_info=_info(),
    )
    assert res.final_position.is_flat()
    assert len(res.trades) == 1
    t = res.trades[0]
    # Short opens at t=61 open=95 (bar 60..119 are at 95). Wait — let me
    # check. t=60 is the first bar of minute 1. Entry market sell from
    # ctx.now=60. First eligible bar is t=60? bar.time>=order.time so 60>=60
    # → eligible. But the order is placed AFTER matching for t=60. Hmm.
    # Actually the flow: at iteration t=60, we match FIRST (no orders yet),
    # THEN push bar to builder (M1 closes), THEN on_bar (places order at
    # ctx.now=60). Next iteration t=61: order.time=60, bar.time=61, 60<=61
    # → eligible. So fill is at t=61 open = 95.
    assert t.entry.price == pytest.approx(95.0)
    # Exit market buy from M1 close at t=120 (ctx.now=120). Next iteration
    # t=121 matches: bar.open=90 → buy back at 90.
    assert t.exit.price == pytest.approx(90.0)
    # Short gross PnL = (entry-exit) * qty * pv = (95-90)*1*50 = 250
    assert t.gross_pnl == pytest.approx(250.0)


# ─── Scenario 10: Bracket entry never fills → no children active ───────────


def test_scenario_bracket_limit_entry_never_fills_no_children_active() -> None:
    """A limit entry that never gets crossed leaves SL/TP forever inactive."""
    bars = _flat_minute_then(
        [_bar(_t(60 + i), o=100.0, h=100.5, low=99.5, c=100.0) for i in range(120)]
    )

    def step0(ctx: StrategyContext) -> None:
        # Limit-buy at 90 — well below the market, never triggers.
        ctx.submit_bracket(
            side=OrderSide.BUY,
            qty=1,
            entry_type=OrderType.LIMIT,
            entry_price=90.0,
            stop_price=89.0,
            target_price=92.0,
        )

    res = BacktestEngine().run_with_bars(
        _ScriptedStrategy([step0]),
        bars=bars,
        symbol_info=_info(),
    )
    # No fills happened
    assert res.final_position.is_flat()
    assert res.trades == []
    # No order filled events
    fills = [e for e in res.event_log if e.type.value == "order_filled"]
    assert fills == []
