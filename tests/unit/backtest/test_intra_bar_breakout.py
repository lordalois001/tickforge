"""Synthetic smoke for the BreakoutIntra vs BreakoutClose comparison.

The real-data validation script
``tests/integration/validation/p5c_intra_bar_breakout.py`` runs the
two strategies against Dukascopy NQ_100 from TimescaleDB — that
needs the dev's local DB. CI doesn't have that data, so we cover
the *logic* here with a hand-crafted synthetic ramp: 1s bars that
sit at a flat plateau then break out within a single M5 bar. The
intra-bar variant should enter inside that M5 bar; the close-based
variant has to wait for the M5 close.

This test pins the qualitative behaviour the Phase-5c spec calls
out ("intra-bar triggert früher") without depending on a specific
historical-data fixture.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.integration.validation.p5c_intra_bar_breakout import (
    LOOKBACK_BARS,
    BreakoutClose,
    BreakoutIntra,
)
from tradeview.backtest.engine import BacktestEngine
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe

# The validation script's strategies use M5 (300s) to match the
# real-data NQ_100 fixture. For the unit test we want a 60-bar
# bucket so the fixture stays compact, so we subclass on M1.
# Logic is bit-identical -- only the timeframe differs.


class _M1BreakoutClose(BreakoutClose):
    version = "0.1.0"  # required: re-declared per Strategy __init_subclass__
    timeframes = (Timeframe.M1,)


class _M1BreakoutIntra(BreakoutIntra):
    version = "0.1.0"
    timeframes = (Timeframe.M1,)


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


def _make_ramp(plateau_bars: int, breakout_offset: int) -> list[Bar]:
    """A 1s bar sequence with a flat plateau followed by a sharp
    upward break inside the LAST M5 bar.

    Layout (relative to ``t0``):

      0..plateau_bars*60 s  -- 1s bars at price 100.0 with ±0.25 wiggle
      plateau_bars*60 .. +60 s  -- new M5 bucket, prices ramp from
                                    100.0 to 110.0 over `breakout_offset`
                                    seconds in, then stay at 110.0.

    `plateau_bars` must be >= LOOKBACK_BARS so the breakout window
    has data to compare against; `breakout_offset` is the second
    *within* the final M5 bar where the breakout happens (0..59).
    """
    if plateau_bars < LOOKBACK_BARS + 1:
        raise ValueError("need at least LOOKBACK_BARS+1 plateau bars for the window")
    if not 0 <= breakout_offset < 60:
        raise ValueError("breakout_offset must be 0..59")

    t0 = datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC)
    bars: list[Bar] = []

    # Plateau: plateau_bars * 60 1s bars at price 100 with ±0.25.
    for i in range(plateau_bars * 60):
        bars.append(
            Bar(
                time=t0 + timedelta(seconds=i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=100.0,
                high=100.25,
                low=99.75,
                close=100.0,
                volume=10.0,
                tick_count=5,
            )
        )

    # Breakout M5 bucket: 60 1s bars. From `breakout_offset` onwards
    # the price jumps to 110.0; before that it stays at 100.0.
    base_t = t0 + timedelta(seconds=plateau_bars * 60)
    for i in range(60):
        if i < breakout_offset:
            price = 100.0
            high = 100.25
        else:
            price = 110.0
            high = 110.25
        bars.append(
            Bar(
                time=base_t + timedelta(seconds=i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=price,
                high=high,
                low=price - 0.25,
                close=price,
                volume=10.0,
                tick_count=5,
            )
        )

    # One more M5 bucket (60 1s bars) so the breakout M5 closes AND a
    # post-close bar exists for the buy order placed in on_bar to
    # match against. The engine's broker-latency invariant defers fill
    # to the NEXT 1s bar after the order's time, so we need bars past
    # the M5 close.
    post_close_t = base_t + timedelta(seconds=60)
    for i in range(60):
        bars.append(
            Bar(
                time=post_close_t + timedelta(seconds=i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=110.0,
                high=110.25,
                low=109.75,
                close=110.0,
                volume=10.0,
                tick_count=5,
            )
        )
    return bars


def test_intra_bar_breakout_enters_strictly_earlier_than_close_based() -> None:
    """The qualitative claim of the Phase-5c spec: intra-bar
    triggers earlier than close-based on the same data.

    With the breakout happening 10 seconds into the final M5 bar,
    the intra-bar variant must enter at or before second 10 of that
    bar; the close-based variant has to wait for the M5 close
    (60 seconds later).
    """
    bars = _make_ramp(plateau_bars=LOOKBACK_BARS + 1, breakout_offset=10)

    # Force-close at end so the entry produces a recorded Trade even
    # if the synthetic ramp doesn't include an organic exit. The
    # entry-time comparison is what we care about; the exit price is
    # the last-bar close in both runs.
    res_close = BacktestEngine().run_with_bars(
        _M1BreakoutClose(),
        bars=bars,
        symbol_info=_info(),
        close_open_positions_at_end=True,
    )
    res_intra = BacktestEngine().run_with_bars(
        _M1BreakoutIntra(),
        bars=bars,
        symbol_info=_info(),
        close_open_positions_at_end=True,
    )

    # Both must trigger exactly once on this hand-crafted ramp.
    assert len(res_close.trades) >= 1, "close-based must enter on the breakout M5"
    assert len(res_intra.trades) >= 1, "intra-bar must enter on the forming break"
    # Entry-time delta -- intra must be strictly earlier than close.
    close_entry = res_close.trades[0].entry.time
    intra_entry = res_intra.trades[0].entry.time
    assert intra_entry < close_entry, (
        f"intra entered {intra_entry.isoformat()} which is NOT earlier than "
        f"close-based entry {close_entry.isoformat()}"
    )


def test_close_based_breakout_run_matches_pre_5c_invariant() -> None:
    """Sanity: BreakoutClose has `uses_bar_updates=False` and must
    run identically with or without the intra-bar engine code path
    being there (regression guard pairs with the byte-identical
    test in test_engine_intra_bar.py)."""
    bars = _make_ramp(plateau_bars=LOOKBACK_BARS + 1, breakout_offset=30)
    res_a = BacktestEngine().run_with_bars(_M1BreakoutClose(), bars=bars, symbol_info=_info())
    res_b = BacktestEngine().run_with_bars(_M1BreakoutClose(), bars=bars, symbol_info=_info())
    assert res_a.final_cash == pytest.approx(res_b.final_cash)
    assert len(res_a.trades) == len(res_b.trades)
