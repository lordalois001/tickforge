"""compute_indicator_series — per-bar overlay values for replay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.aggregation.bar_builder import BarBuilder
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.gui.replay.indicator_series import (
    IndicatorSeriesBundle,
    compute_indicator_series,
)
from tradeview.indicators.base import IndicatorCache
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _s1_bars(n: int) -> list[Bar]:
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0 + i * 0.1,
            high=100.25 + i * 0.1,
            low=99.75 + i * 0.1,
            close=100.0 + i * 0.1,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


class _SmaUser(Strategy):
    """Touches an SMA(period=5) on M1 to land it in the cache."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        ctx.indicator("sma", period=5, timeframe=Timeframe.M1)


class _MultiIndicator(Strategy):
    """One main-pane (SMA), one sub-pane (RSI) — both on M1."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        ctx.indicator("sma", period=5, timeframe=Timeframe.M1)
        ctx.indicator("rsi", period=7, timeframe=Timeframe.M1)


class _NoOp(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _m1_bars_from_backtest(s1_bars: list[Bar]) -> list[Bar]:
    """The engine internally builds M1 bars from S1; we replicate that
    here so the test bars match what the indicator was fed at runtime.
    """
    builder = BarBuilder(symbol="ES", timeframe=Timeframe.M1)
    out = []
    for sb in s1_bars:
        closed = builder.push_bar(sb)
        if closed is not None:
            out.append(closed)
    return out


def test_empty_cache_returns_empty_bundle() -> None:
    cache = IndicatorCache(symbol="ES")
    bundle = compute_indicator_series(
        indicator_cache=cache,
        primary_bars=[],
        primary_timeframe=Timeframe.M1,
    )
    assert isinstance(bundle, IndicatorSeriesBundle)
    assert bundle.main == []
    assert bundle.sub == []
    assert bundle.skipped == []


def test_no_bars_returns_empty_even_with_cached_indicators() -> None:
    s1 = _s1_bars(180)
    res = BacktestEngine().run_with_bars(_SmaUser(), bars=s1, symbol_info=_info())
    assert res.indicator_cache is not None
    bundle = compute_indicator_series(
        indicator_cache=res.indicator_cache,
        primary_bars=[],
        primary_timeframe=Timeframe.M1,
    )
    assert list(bundle) == []


def test_main_pane_indicator_routed_correctly() -> None:
    s1 = _s1_bars(360)  # 6 M1 bars
    res = BacktestEngine().run_with_bars(_SmaUser(), bars=s1, symbol_info=_info())
    assert res.indicator_cache is not None
    m1_bars = _m1_bars_from_backtest(s1)

    bundle = compute_indicator_series(
        indicator_cache=res.indicator_cache,
        primary_bars=m1_bars,
        primary_timeframe=Timeframe.M1,
    )

    assert len(bundle.main) == 1
    assert bundle.sub == []
    series = bundle.main[0]
    assert series.name == "sma"
    assert series.params == {"period": 5}
    assert series.timeframe is Timeframe.M1
    assert series.pane == "main"
    assert len(series.values) == len(m1_bars)
    # First period-1 values None (insufficient history), then real values.
    assert series.values[3] is None
    assert series.values[4] is not None


def test_sub_pane_indicator_routed_correctly() -> None:
    s1 = _s1_bars(600)  # 10 M1 bars
    res = BacktestEngine().run_with_bars(_MultiIndicator(), bars=s1, symbol_info=_info())
    assert res.indicator_cache is not None
    m1_bars = _m1_bars_from_backtest(s1)

    bundle = compute_indicator_series(
        indicator_cache=res.indicator_cache,
        primary_bars=m1_bars,
        primary_timeframe=Timeframe.M1,
    )

    assert len(bundle.main) == 1
    assert len(bundle.sub) == 1
    assert bundle.main[0].name == "sma"
    assert bundle.sub[0].name == "rsi"
    assert bundle.sub[0].pane == "sub"


def test_handle_id_format_is_stable() -> None:
    s1 = _s1_bars(360)
    res = BacktestEngine().run_with_bars(_SmaUser(), bars=s1, symbol_info=_info())
    assert res.indicator_cache is not None
    m1_bars = _m1_bars_from_backtest(s1)
    bundle = compute_indicator_series(
        indicator_cache=res.indicator_cache,
        primary_bars=m1_bars,
        primary_timeframe=Timeframe.M1,
    )
    assert bundle.main[0].handle_id == "sma(period=5)@1m"


def test_off_timeframe_indicator_is_skipped() -> None:
    """An indicator cached at a non-primary TF lands in `skipped`."""
    cache = IndicatorCache(symbol="ES")
    cache.get("sma", period=10, timeframe=Timeframe.M5)
    m1_bars = _m1_bars_from_backtest(_s1_bars(360))
    bundle = compute_indicator_series(
        indicator_cache=cache,
        primary_bars=m1_bars,
        primary_timeframe=Timeframe.M1,
    )
    assert bundle.main == []
    assert bundle.sub == []
    assert len(bundle.skipped) == 1
    assert "timeframe" in bundle.skipped[0][1]


def test_by_id_lookup() -> None:
    s1 = _s1_bars(600)
    res = BacktestEngine().run_with_bars(_MultiIndicator(), bars=s1, symbol_info=_info())
    assert res.indicator_cache is not None
    m1_bars = _m1_bars_from_backtest(s1)
    bundle = compute_indicator_series(
        indicator_cache=res.indicator_cache,
        primary_bars=m1_bars,
        primary_timeframe=Timeframe.M1,
    )
    by_id = bundle.by_id()
    assert "sma(period=5)@1m" in by_id
    assert "rsi(period=7)@1m" in by_id


def test_result_carries_indicator_cache() -> None:
    """Phase-5 contract: BacktestResult exposes the indicator cache."""
    s1 = _s1_bars(120)
    res = BacktestEngine().run_with_bars(_NoOp(), bars=s1, symbol_info=_info())
    assert res.indicator_cache is not None
    assert isinstance(res.indicator_cache, IndicatorCache)
    # NoOp didn't request any indicators.
    assert len(res.indicator_cache) == 0


if __name__ == "__main__":
    pytest.main([__file__])
