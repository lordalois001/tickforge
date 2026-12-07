"""Smoke test for the AsiaFakeout strategy port.

Asserts the strategy is importable, discoverable, instantiable via the
optimizer contract (`from_params`), and that `on_bar` runs without
crashing against a synthetic NQ_100 M5 Bar in both the Asia-window
(box-building) and London-window (signal-eligibility) phases.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from strategies.asia_fakeout import AsiaFakeout

from tradeview.backtest.broker import SimulatedBroker
from tradeview.backtest.commission import PerContract
from tradeview.data.types import Bar, Timeframe
from tradeview.discovery.registry import Registry
from tradeview.strategy.context import BacktestContext


def _ctx() -> BacktestContext:
    broker = SimulatedBroker(
        symbol="NQ_100",
        point_value=2.0,  # MNQ: $2 per point
        tick_size=0.25,
        initial_cash=100_000.0,
        commission=PerContract(rate=0.0),
    )
    return BacktestContext(broker=broker, allowed_timeframes=(Timeframe.M5,))


def _m5(time: datetime, *, open_: float, high: float, low: float, close: float) -> Bar:
    return Bar(
        time=time,
        symbol="NQ_100",
        timeframe=Timeframe.M5,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1000.0,
        tick_count=100,
    )


def test_strategy_metadata() -> None:
    assert AsiaFakeout.name == "Asia Fakeout"
    assert AsiaFakeout.version == "1.0.1"
    assert AsiaFakeout.timeframes == (Timeframe.M5,)


def test_strategy_is_instantiable_via_from_params() -> None:
    # The optimizer (Phase 5b) instantiates strategies via
    # `cls.from_params({...})`. If __init__ required positional args
    # without an override, __init_subclass__ would have raised at
    # class-definition time — the very fact that import succeeded
    # already proves the contract. Instantiating here makes the
    # guarantee explicit and pins the pip_size default to the NQ point.
    strat = AsiaFakeout.from_params({"atr_period": 10, "rr_ratio": 1.5})
    assert strat.atr_period == 10
    assert strat.rr_ratio == 1.5
    assert strat.pip_size == 1.0


def test_on_bar_callable_with_nq_m5_bar() -> None:
    # End-to-end smoke: on_start + on_bar over an Asia bar and a
    # London bar. Asserts no exception is raised and the strategy
    # correctly tracks the Asia box without entering a trade (no
    # fakeout in this minimal sequence).
    strat = AsiaFakeout.from_params({})
    ctx = _ctx()

    # Asia window: 02:00 UTC, within default 00:00-06:00 Asia session.
    asia_time = datetime(2026, 1, 5, 2, 0, 0, tzinfo=UTC)
    ctx.set_clock(asia_time)
    strat.on_start(ctx)
    asia_bar = _m5(asia_time, open_=20000.0, high=20050.0, low=19950.0, close=20025.0)
    strat.on_bar(ctx, asia_bar)
    assert strat.asia_high == 20050.0
    assert strat.asia_low == 19950.0
    assert not strat.traded_this_session

    # London window: 08:00 UTC, within default 07:00-11:00 London.
    london_time = asia_time + timedelta(hours=6)
    ctx.set_clock(london_time)
    london_bar = _m5(london_time, open_=20025.0, high=20040.0, low=20010.0, close=20020.0)
    # No fakeout: bar is fully inside the Asia box, so no trade either.
    strat.on_bar(ctx, london_bar)
    assert not strat.traded_this_session
    assert ctx.position().is_flat()


def test_discovery_finds_the_strategy() -> None:
    # The GUI strategy-picker calls Registry.scan() — if AsiaFakeout
    # isn't in the result, the picker is empty. This is the test that
    # would have caught the original ImportError bug.
    strategies_dir = Path(__file__).resolve().parents[3] / "strategies"
    result = Registry().scan(strategies_dir=strategies_dir, detectors_dir=None)
    names = [cls.__name__ for cls in result.strategies.values()]
    assert "AsiaFakeout" in names, f"AsiaFakeout missing from discovery; errors: {result.errors}"


def test_candle_belongs_to_the_session_of_its_open_time() -> None:
    """The 05:55 candle closes at 06:00 but still belongs to the Asia box."""
    from datetime import UTC, datetime

    from tradeview.data.types import Bar, Timeframe

    strategy = AsiaFakeout()
    strategy.on_start(None)  # type: ignore[arg-type]
    bar = Bar(
        time=datetime(2024, 1, 2, 5, 55, tzinfo=UTC),
        symbol="X",
        timeframe=Timeframe.M5,
        open=100.0,
        high=105.0,
        low=95.0,
        close=101.0,
        volume=None,
        tick_count=1,
        buy_volume=None,
        sell_volume=None,
        vwap=None,
    )

    strategy.on_bar(None, bar)  # type: ignore[arg-type]

    assert (strategy.asia_high, strategy.asia_low) == (105.0, 95.0)
