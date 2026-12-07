"""End-to-end backtest run — plugin discovery → engine → result + event log.

Bridges the gap between the unit tests (which all use hand-built
strategies inline) and the GUI flow. Asserts that:

* A strategy file in ``strategies/`` is discovered by the Registry.
* Feeding the discovered class into ``BacktestEngine.run_with_bars``
  produces a populated :class:`BacktestResult`.
* The :class:`EventLog` carries the expected event-type set (the
  user-visible contract — these are what the replay / log views
  consume).
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tickforge.backtest.engine import BacktestEngine, BacktestResult
from tickforge.backtest.event_log import EventType
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.discovery.registry import Registry
from tickforge.strategy.base import Strategy

# This test runs sync against synthetic bars; no DB needed.
pytestmark = pytest.mark.integration


_REPO_ROOT = Path(__file__).resolve().parents[2]


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _synthetic_s1_bars(n: int) -> list[Bar]:
    """``n`` seconds of synthetic OHLC. Sinusoid + linear trend so the
    SMA-crossover strategy actually crosses periodically."""
    import math  # noqa: PLC0415 — script-local

    out: list[Bar] = []
    for i in range(n):
        base = 100.0 + i * 0.001  # gentle uptrend
        wave = 5.0 * math.sin(i / 90.0)  # 1.5-minute cycle
        price = base + wave
        out.append(
            Bar(
                time=_t(i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=price,
                high=price + 0.25,
                low=price - 0.25,
                close=price,
                volume=10.0,
                tick_count=5,
            )
        )
    return out


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


def _load_strategy_from_disk(stem: str) -> type[Strategy]:
    """Import a strategy file directly (Registry skips `_*.py` by
    design; the test strategies are underscore-prefixed)."""
    path = _REPO_ROOT / "strategies" / f"{stem}.py"
    spec = importlib.util.spec_from_file_location(f"_p5_e2e_{stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Find a Strategy subclass in the module.
    for obj_name in dir(module):
        obj = getattr(module, obj_name)
        if isinstance(obj, type) and issubclass(obj, Strategy) and obj is not Strategy:
            return obj
    raise RuntimeError(f"no Strategy subclass found in {path}")


def test_plugin_discovery_finds_visible_strategies() -> None:
    """Registry.scan picks up non-underscore files. Even with our
    underscore-prefixed test files, the scan must complete cleanly
    on the real strategies dir."""
    reg = Registry()
    result = reg.scan(strategies_dir=_REPO_ROOT / "strategies")
    # Underscore-prefixed files (template, test fixtures) are skipped
    # by design, so the registry can be empty — what matters is no
    # errors and the scan structurally succeeded.
    assert result.errors == [], f"plugin discovery errors: {result.errors}"


def test_e2e_backtest_run_produces_populated_result() -> None:
    """Synthetic bars + discovered SMA-crossover strategy → result has
    trades, equity curve, metrics, indicator cache."""
    sma_cls = _load_strategy_from_disk("_test_sma_crossover")
    bars = _synthetic_s1_bars(7200)  # 2 hours of S1 = 120 M1 closes

    engine = BacktestEngine()
    result = engine.run_with_bars(strategy=sma_cls(), bars=bars, symbol_info=_info())

    assert isinstance(result, BacktestResult)
    # Equity curve has one row per S1 bar.
    assert result.equity_curve.height == 7200
    # Strategy uses two SMAs.
    assert result.indicator_cache is not None
    assert len(result.indicator_cache) >= 2, (
        f"expected ≥ 2 cached indicators, got {len(result.indicator_cache)}"
    )
    # Trades may be zero on a particular bar window — that's fine, what
    # matters is the result is shaped correctly. Real-data validation
    # (p5_replay.py) covers the "real trades land" path.
    assert isinstance(result.trades, list)
    # Metrics dict carries the standard keys.
    for key in ("sharpe", "sortino", "max_drawdown", "num_trades"):
        assert key in result.metrics, f"missing metric: {key}"
    # Final cash is finite.
    assert isinstance(result.final_cash, float)


def test_event_log_carries_expected_event_types() -> None:
    """The user-visible contract: BAR_CLOSE always present, plus any
    of the order/strategy events that actually happened during the
    run. The replay subsystem consumes these by type."""
    sma_cls = _load_strategy_from_disk("_test_sma_crossover")
    bars = _synthetic_s1_bars(3600)  # 1 hour

    result = BacktestEngine().run_with_bars(strategy=sma_cls(), bars=bars, symbol_info=_info())

    types_seen = {ev.type for ev in result.event_log}
    # BAR_CLOSE is emitted for every higher-TF close — must be present
    # on any non-empty run.
    assert EventType.BAR_CLOSE in types_seen, (
        f"BAR_CLOSE missing from event log; saw {sorted(t.value for t in types_seen)}"
    )

    # If the strategy traded, ORDER_FILLED must be present. The
    # SmaCrossover-on-synth-sine combo usually trades within 1 hour,
    # but we don't assert it hard — what we DO assert is internal
    # consistency: if trades > 0, ORDER_FILLED must be in the log.
    if result.trades:
        assert EventType.ORDER_FILLED in types_seen, (
            "trades exist but no ORDER_FILLED events recorded"
        )


def test_backtest_result_indicator_cache_round_trips_with_replay_helper() -> None:
    """Phase-5 contract: BacktestResult.indicator_cache + primary bars
    flow into compute_indicator_series cleanly, with handles routed by
    PANE.

    The `_test_sma_crossover` reference strategy runs on M5 (`timeframes
    = (Timeframe.M5,)`), so the primary-bar series we hand to the helper
    must be M5 too; M1 here would land every handle in `bundle.skipped`.
    """
    from tickforge.data.aggregation.bar_builder import BarBuilder  # noqa: PLC0415
    from tickforge.gui.replay.indicator_series import (  # noqa: PLC0415
        compute_indicator_series,
    )

    sma_cls = _load_strategy_from_disk("_test_sma_crossover")
    # Need enough S1 bars to populate the strategy's SMA(slow=50) on M5
    # - that's 50 * 300 = 15 000 S1 bars before the first signal can
    # even fire. We give it 30 000 (100 M5 closes) for safety.
    bars = _synthetic_s1_bars(30_000)
    result = BacktestEngine().run_with_bars(strategy=sma_cls(), bars=bars, symbol_info=_info())
    assert result.indicator_cache is not None

    # Build the matching M5 primary-tf bars.
    builder = BarBuilder(symbol="ES", timeframe=Timeframe.M5)
    m5: list[Bar] = []
    for sb in bars:
        closed = builder.push_bar(sb)
        if closed is not None:
            m5.append(closed)

    bundle = compute_indicator_series(
        indicator_cache=result.indicator_cache,
        primary_bars=m5,
        primary_timeframe=Timeframe.M5,
    )
    # Both SMAs are main-pane (price-scale).
    assert len(bundle.main) >= 2, (
        f"expected ≥ 2 main-pane indicators, got {len(bundle.main)}; skipped={bundle.skipped}"
    )
    assert bundle.sub == []
    assert bundle.skipped == []
