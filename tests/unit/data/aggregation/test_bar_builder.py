"""Tests for `tickforge.data.aggregation.bar_builder.BarBuilder`.

Property + snapshot + equivalence coverage per CLAUDE.md → Architektur-
Invarianten:

* `push_tick` (live path) and `push_bar` (backtest path) must produce
  byte-for-byte identical higher-TF bars from the same underlying market
  data — this is the equivalence test, mandatory.
* NULL semantics are the same as `TickAggregator`: any-NULL → NULL.
* Bucket detection is timeframe-aware (1m / 5m / 15m).
* Hypothesis property tests for OHLC bounds and volume math.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from math import isclose

import polars as pl
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tickforge.data.aggregation.bar_builder import BarBuilder
from tickforge.data.aggregation.tick_aggregator import TickAggregator
from tickforge.data.types import BAR_SCHEMA, TICK_SCHEMA, Bar, Tick, Timeframe

# ─── helpers ─────────────────────────────────────────────────────────────────


def _ticks_to_df(ticks: Sequence[Tick]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "time": t.time,
                "symbol": t.symbol,
                "bid": t.bid,
                "ask": t.ask,
                "last_price": t.last_price,
                "last_volume": t.last_volume,
                "bid_volume": t.bid_volume,
                "ask_volume": t.ask_volume,
                "aggressor_side": t.aggressor_side,
            }
            for t in ticks
        ],
        schema=TICK_SCHEMA,
    )


def _drain_via_push_tick(ticks: Sequence[Tick], tf: Timeframe) -> list[Bar]:
    builder = BarBuilder("X", tf)
    out: list[Bar] = []
    for t in ticks:
        bar = builder.push_tick(t)
        if bar is not None:
            out.append(bar)
    final = builder.close()
    if final is not None:
        out.append(final)
    return out


def _drain_via_push_bar(ticks: Sequence[Tick], tf: Timeframe) -> list[Bar]:
    """Aggregate ticks → 1s bars first, then feed those into BarBuilder."""
    s1_bars = list(TickAggregator.iter_bars(TickAggregator().aggregate_batch(_ticks_to_df(ticks))))
    builder = BarBuilder("X", tf)
    out: list[Bar] = []
    for b in s1_bars:
        bar = builder.push_bar(b)
        if bar is not None:
            out.append(bar)
    final = builder.close()
    if final is not None:
        out.append(final)
    return out


# ─── construction ────────────────────────────────────────────────────────────


def test_construction_with_s1_raises() -> None:
    with pytest.raises(ValueError, match="higher timeframes"):
        BarBuilder("ES", Timeframe.S1)


def test_construction_with_higher_timeframes_works() -> None:
    for tf in (Timeframe.M1, Timeframe.M5, Timeframe.M15):
        builder = BarBuilder("ES", tf)
        assert builder.symbol == "ES"
        assert builder.timeframe is tf
        assert builder.current() is None


# ─── push_tick: per-bucket behaviour ─────────────────────────────────────────


def test_push_tick_does_not_emit_until_bucket_closes() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t0 = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    for i in range(10):
        bar = builder.push_tick(
            Tick(
                time=t0 + timedelta(milliseconds=100 * i),
                symbol="ES",
                last_price=100.0 + i,
                last_volume=1.0,
            )
        )
        assert bar is None
    # The forming bar is reachable via current()
    forming = builder.current()
    assert forming is not None
    assert forming.time == datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    assert forming.open == 100.0
    assert forming.close == 109.0


def test_push_tick_emits_closed_bar_on_bucket_boundary() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t0 = datetime(2024, 6, 1, 9, 30, 30, tzinfo=UTC)
    builder.push_tick(Tick(time=t0, symbol="ES", last_price=100.0, last_volume=1.0))
    builder.push_tick(
        Tick(
            time=t0 + timedelta(seconds=10),
            symbol="ES",
            last_price=101.0,
            last_volume=1.0,
        )
    )
    # A tick in the next M1 bucket → previous bar closes
    closed = builder.push_tick(
        Tick(
            time=datetime(2024, 6, 1, 9, 31, 0, tzinfo=UTC),
            symbol="ES",
            last_price=102.0,
            last_volume=1.0,
        )
    )
    assert closed is not None
    assert closed.time == datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    assert closed.timeframe is Timeframe.M1
    assert closed.open == 100.0
    assert closed.close == 101.0
    assert closed.volume == 2.0


def test_close_flushes_open_bar() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 5, tzinfo=UTC)
    builder.push_tick(Tick(time=t, symbol="ES", last_price=100.0, last_volume=1.0))
    bar = builder.close()
    assert bar is not None
    assert bar.time == datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    # After close, no state left
    assert builder.current() is None
    assert builder.close() is None


def test_close_on_empty_builder_returns_none() -> None:
    builder = BarBuilder("ES", Timeframe.M5)
    assert builder.close() is None


# ─── timeframe-specific bucketing ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("tf", "expected_bucket_seconds"),
    [(Timeframe.M1, 60), (Timeframe.M5, 300), (Timeframe.M15, 900)],
)
def test_bucket_floor_uses_timeframe_seconds(tf: Timeframe, expected_bucket_seconds: int) -> None:
    builder = BarBuilder("X", tf)
    # A time 7s into the first bucket of the day
    t = datetime(2024, 6, 1, 0, 0, 7, tzinfo=UTC)
    builder.push_tick(Tick(time=t, symbol="X", last_price=1.0))
    forming = builder.current()
    assert forming is not None
    # Bucket start = 00:00:00 for all (each tf brackets second 7)
    assert forming.time == datetime(2024, 6, 1, 0, 0, 0, tzinfo=UTC)

    # A tick exactly at expected_bucket_seconds must start a new bucket → close previous.
    t2 = datetime(2024, 6, 1, 0, 0, 0, tzinfo=UTC) + timedelta(seconds=expected_bucket_seconds)
    closed = builder.push_tick(Tick(time=t2, symbol="X", last_price=2.0))
    assert closed is not None
    assert closed.time == datetime(2024, 6, 1, 0, 0, 0, tzinfo=UTC)


# ─── input validation ──────────────────────────────────────────────────────


def test_push_tick_rejects_foreign_symbol() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    with pytest.raises(ValueError, match="symbol mismatch"):
        builder.push_tick(
            Tick(time=datetime(2024, 6, 1, tzinfo=UTC), symbol="NQ_100", last_price=1.0)
        )


def test_push_bar_rejects_non_s1_input() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    bar = Bar(
        time=datetime(2024, 6, 1, tzinfo=UTC),
        symbol="ES",
        timeframe=Timeframe.M5,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
    )
    with pytest.raises(ValueError, match="expects 1s bars"):
        builder.push_bar(bar)


def test_push_tick_rejects_non_monotonic_time() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 5, tzinfo=UTC)
    builder.push_tick(Tick(time=t, symbol="ES", last_price=1.0))
    with pytest.raises(ValueError, match="non-monotonic"):
        builder.push_tick(Tick(time=t - timedelta(seconds=1), symbol="ES", last_price=1.0))


# ─── NULL propagation ──────────────────────────────────────────────────────


def test_volume_null_when_any_tick_lacks_volume() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    builder.push_tick(Tick(time=t, symbol="ES", last_price=100.0, last_volume=2.0))
    builder.push_tick(
        Tick(time=t + timedelta(seconds=10), symbol="ES", last_price=101.0)  # no volume
    )
    bar = builder.close()
    assert bar is not None
    assert bar.volume is None
    assert bar.vwap is None


def test_buy_sell_volume_null_when_any_aggressor_missing() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    builder.push_tick(
        Tick(time=t, symbol="ES", last_price=100.0, last_volume=2.0, aggressor_side="buy")
    )
    builder.push_tick(
        Tick(time=t + timedelta(seconds=5), symbol="ES", last_price=100.0, last_volume=3.0)
    )
    bar = builder.close()
    assert bar is not None
    assert bar.buy_volume is None
    assert bar.sell_volume is None


def test_all_volumes_and_aggressors_present_produces_full_breakdown() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    builder.push_tick(
        Tick(time=t, symbol="ES", last_price=100.0, last_volume=2.0, aggressor_side="buy")
    )
    builder.push_tick(
        Tick(
            time=t + timedelta(seconds=5),
            symbol="ES",
            last_price=100.0,
            last_volume=3.0,
            aggressor_side="sell",
        )
    )
    bar = builder.close()
    assert bar is not None
    assert bar.volume == 5.0
    assert bar.buy_volume == 2.0
    assert bar.sell_volume == 3.0


# ─── price selection: last_price vs mid ─────────────────────────────────────


def test_push_tick_uses_last_price_when_present() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    # mid would be 100.5; last_price=99 wins
    builder.push_tick(
        Tick(time=t, symbol="ES", bid=100.0, ask=101.0, last_price=99.0, last_volume=1.0)
    )
    bar = builder.close()
    assert bar is not None
    assert bar.open == 99.0


def test_push_tick_falls_back_to_mid() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    t = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    builder.push_tick(Tick(time=t, symbol="ES", bid=100.0, ask=101.0))
    bar = builder.close()
    assert bar is not None
    assert bar.open == 100.5


# ─── push_bar smoke ──────────────────────────────────────────────────────────


def test_push_bar_aggregates_60_one_second_bars_to_one_m1_bar() -> None:
    builder = BarBuilder("ES", Timeframe.M1)
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    for i in range(60):
        builder.push_bar(
            Bar(
                time=base + timedelta(seconds=i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=100.0 + i,
                high=100.0 + i,
                low=100.0 + i,
                close=100.0 + i,
                volume=10.0,
                tick_count=1,
                vwap=100.0 + i,
            )
        )
    bar = builder.close()
    assert bar is not None
    assert bar.time == base
    assert bar.open == 100.0
    assert bar.close == 159.0
    assert bar.high == 159.0
    assert bar.low == 100.0
    assert bar.volume == 600.0
    assert bar.tick_count == 60


# ─── Hypothesis property tests ──────────────────────────────────────────────


@st.composite
def _ticks_spanning_a_minute(draw: st.DrawFn) -> list[Tick]:
    """Random tick stream over a single 1-minute window."""
    n = draw(st.integers(min_value=2, max_value=120))
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    times = sorted(
        draw(st.lists(st.integers(min_value=0, max_value=59_999), min_size=n, max_size=n))
    )
    prices = draw(
        st.lists(
            st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
            min_size=n,
            max_size=n,
        )
    )
    vols = draw(
        st.lists(
            st.floats(min_value=0.1, max_value=1e3, allow_nan=False, allow_infinity=False),
            min_size=n,
            max_size=n,
        )
    )
    return [
        Tick(
            time=base + timedelta(milliseconds=ms),
            symbol="X",
            last_price=p,
            last_volume=v,
        )
        for ms, p, v in zip(times, prices, vols, strict=True)
    ]


@given(_ticks_spanning_a_minute())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=40)
def test_property_ohlc_invariants_via_push_tick(ticks: list[Tick]) -> None:
    bars = _drain_via_push_tick(ticks, Timeframe.M1)
    assert len(bars) == 1
    bar = bars[0]
    prices = [t.last_price for t in ticks]
    vols = [t.last_volume for t in ticks]
    assert all(p is not None for p in prices)
    assert all(v is not None for v in vols)
    assert isclose(bar.open, prices[0])
    assert isclose(bar.close, prices[-1])
    assert isclose(bar.high, max(prices))  # type: ignore[type-var]
    assert isclose(bar.low, min(prices))  # type: ignore[type-var]
    assert isclose(bar.volume, sum(vols))  # type: ignore[arg-type]
    # VWAP can land an ulp outside [low, high] due to FP rounding in the
    # divide; clamp with isclose so degenerate single-price seeds like
    # `[(1.9, 1), (1.9, 2)]` → vwap=1.8999999999999997 don't flake the
    # property test.
    assert bar.vwap is not None
    assert bar.low <= bar.vwap or isclose(bar.low, bar.vwap)
    assert bar.vwap <= bar.high or isclose(bar.vwap, bar.high)


@given(_ticks_spanning_a_minute())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=40)
def test_property_high_ge_low_and_ohlc_bounded(ticks: list[Tick]) -> None:
    bars = _drain_via_push_tick(ticks, Timeframe.M1)
    bar = bars[0]
    assert bar.high >= bar.low
    assert bar.high >= bar.open
    assert bar.high >= bar.close
    assert bar.low <= bar.open
    assert bar.low <= bar.close


# ─── EQUIVALENCE — the mandatory property ───────────────────────────────────


@given(_ticks_spanning_a_minute())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=30)
def test_equivalence_push_tick_vs_push_bar_via_tickaggregator(ticks: list[Tick]) -> None:
    """The same underlying market data must yield identical M1 bars whether
    consumed as raw ticks (live path) or as 1s bars (backtest path)."""
    via_ticks = _drain_via_push_tick(ticks, Timeframe.M1)
    via_bars = _drain_via_push_bar(ticks, Timeframe.M1)

    assert len(via_ticks) == len(via_bars)
    for a, b in zip(via_ticks, via_bars, strict=True):
        assert a.time == b.time
        assert a.symbol == b.symbol
        assert a.timeframe == b.timeframe
        assert isclose(a.open, b.open)
        assert isclose(a.high, b.high)
        assert isclose(a.low, b.low)
        assert isclose(a.close, b.close)
        if a.volume is None or b.volume is None:
            assert a.volume is None and b.volume is None
        else:
            assert isclose(a.volume, b.volume)
        if a.vwap is None or b.vwap is None:
            assert a.vwap is None and b.vwap is None
        else:
            assert isclose(a.vwap, b.vwap, rel_tol=1e-9)
        assert a.tick_count == b.tick_count


def test_equivalence_with_aggressor_side_data() -> None:
    """Equivalence must also hold when aggressor_side is uniformly populated
    (so buy/sell volume splits propagate from 1s bars correctly)."""
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)
    ticks = []
    for s in range(2):
        for i in range(5):
            ticks.append(
                Tick(
                    time=base + timedelta(seconds=s * 30, milliseconds=200 * i),
                    symbol="X",
                    last_price=100.0 + s + 0.1 * i,
                    last_volume=2.0,
                    aggressor_side="buy" if i % 2 == 0 else "sell",
                )
            )

    via_ticks = _drain_via_push_tick(ticks, Timeframe.M1)
    via_bars = _drain_via_push_bar(ticks, Timeframe.M1)

    assert len(via_ticks) == len(via_bars) == 1
    a, b = via_ticks[0], via_bars[0]
    assert isclose(a.buy_volume, b.buy_volume)  # type: ignore[arg-type]
    assert isclose(a.sell_volume, b.sell_volume)  # type: ignore[arg-type]


# ─── warmup ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_warmup_replays_underlying_1s_bars() -> None:
    """warmup() asks a repository for the underlying 1s bars and replays them."""
    base = datetime(2024, 6, 1, 9, 30, 0, tzinfo=UTC)

    class FakeRepo:
        async def get_bars(
            self,
            symbol: str,
            timeframe: Timeframe,
            start: datetime,
            end: datetime,
        ) -> pl.DataFrame:
            # Only used with S1; pretend we have 30 seconds of bars
            assert symbol == "ES"
            assert timeframe is Timeframe.S1
            rows = [
                {
                    "time": start + timedelta(seconds=i),
                    "symbol": "ES",
                    "timeframe": "1s",
                    "open": 100.0 + i,
                    "high": 100.0 + i,
                    "low": 100.0 + i,
                    "close": 100.0 + i,
                    "volume": 1.0,
                    "tick_count": 1,
                    "buy_volume": None,
                    "sell_volume": None,
                    "vwap": 100.0 + i,
                }
                for i in range(30)
            ]
            return pl.DataFrame(rows, schema=BAR_SCHEMA)

    builder = BarBuilder("ES", Timeframe.M1)
    # Now is 30s into the M1 bucket; warmup should pull seconds 0..29 of the bucket.
    now = base + timedelta(seconds=30)
    await builder.warmup(FakeRepo(), now)  # type: ignore[arg-type]
    forming = builder.current()
    assert forming is not None
    assert forming.time == base
    assert forming.open == 100.0
    assert forming.close == 129.0
    assert forming.high == 129.0
    assert forming.low == 100.0
    assert forming.volume == 30.0
