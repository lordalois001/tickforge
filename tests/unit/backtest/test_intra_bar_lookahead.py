"""Canonical look-ahead property test for Phase 5c intra-bar callbacks.

The CLAUDE.md Strategy-Lifecycle invariant states that
``forming_bar.close`` at the time of any ``on_bar_update`` call must
be the last *completed* 1s-bar close — never future data. Hypothesis
generates random 1s OHLC sequences across many shapes; for each
generated sequence the engine runs an instrumented strategy that
records every forming-bar snapshot together with the 1s bar that
triggered the callback. The property: for every recorded snapshot,
the forming close is <= the running max of 1s closes up to and
including the trigger bar.

This is the canonical guard; the snapshot version in
test_engine_intra_bar.py is for tight regression visibility on a
fixed sequence. They test the same invariant from two angles.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tickforge.backtest.engine import BacktestEngine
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
    """Build a deterministic 1s bar sequence from a list of close prices.

    Open is the previous close (or `closes[0]` for the first bar);
    high/low are widened by a fixed half-tick so the OHLC is internally
    consistent without depending on hypothesis to generate four
    correlated floats per bar.
    """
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


class _LookaheadProbe(Strategy):
    """Records every (forming_bar.close, ctx.now) pair from
    on_bar_update so the test can compare against running 1s closes."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)
    uses_bar_updates = True

    def __init__(self) -> None:
        super().__init__()
        # (ctx_now_iso, forming_close, is_closed)
        self.snapshots: list[tuple[str, float, bool]] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        self.snapshots.append((ctx.now.isoformat(), forming_bar.close, is_closed))


@settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    seed_price=st.floats(min_value=50.0, max_value=500.0),
    deltas=st.lists(
        st.floats(min_value=-1.0, max_value=1.0),
        min_size=2,
        max_size=200,
    ),
)
def test_forming_bar_close_never_exceeds_running_max_of_1s_closes(
    seed_price: float, deltas: list[float]
) -> None:
    """Hypothesis canonical: for every generated 1s sequence, every
    forming-bar.close at on_bar_update time must be <= the running
    max of all 1s closes up to and including the trigger bar. A
    violation means the engine showed the strategy a value from a
    future 1s bar.
    """
    # Build closes from cumulative deltas so consecutive bars don't
    # jump by absurd amounts; the test isn't about gap-handling.
    closes: list[float] = []
    price = seed_price
    for delta in deltas:
        price = max(0.01, price + delta)  # avoid non-positive prices
        closes.append(price)

    bars = _bars_from_closes(closes)
    probe = _LookaheadProbe()
    BacktestEngine().run_with_bars(strategy=probe, bars=bars, symbol_info=_info())

    # The forming-update at ctx.now = s1[k].time + 1s sees a state
    # built from s1[0..k]. The "future" set is s1[k+1..]. Cap the
    # forming close by the running max up to and including k.
    cum_max: dict[str, float] = {}
    running_max = float("-inf")
    for b in bars:
        running_max = max(running_max, b.close)
        cum_max[(b.time + timedelta(seconds=1)).isoformat()] = running_max

    for ctx_now_iso, forming_close, is_closed in probe.snapshots:
        if is_closed:
            # is_closed=True fires with the closed_bar (a higher-TF
            # bar). The closed-bar's close is itself bounded by the
            # 1s closes that contributed to it -- the same upper
            # bound applies, so we don't need a special case.
            pass
        upper = cum_max[ctx_now_iso]
        assert forming_close <= upper + 1e-9, (
            f"look-ahead: forming.close={forming_close} > running max "
            f"s1.close={upper} at {ctx_now_iso}\n"
            f"closes: {closes}"
        )
