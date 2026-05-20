"""Tests for `tradeview.data.aggregation.tick_aggregator.TickAggregator`.

Property-based + snapshot + NULL-propagation coverage. Per CLAUDE.md →
Architektur-Invarianten:
* Tick-Aggregation must produce identical output in batch and incremental
  modes (equivalence test is mandatory).
* Hypothesis property tests are mandatory for OHLC/volume math.
* `None`/NULL means "unknown" — never substitute 0.

The aggregator picks an effective price per tick as
`last_price if not None else (bid + ask) / 2`; aggressor-derived buy/sell
volumes are only populated when *every* tick in the second has an
aggressor_side (CLAUDE.md → Volumen-Semantik).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from math import isclose

import polars as pl
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tradeview.data.aggregation.tick_aggregator import TickAggregator
from tradeview.data.types import BAR_SCHEMA, TICK_SCHEMA, Bar, Tick, Timeframe

# ─── helpers ─────────────────────────────────────────────────────────────────


def _ticks_to_df(ticks: Sequence[Tick]) -> pl.DataFrame:
    rows = [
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
    ]
    return pl.DataFrame(rows, schema=TICK_SCHEMA)


def _second(year: int, month: int, day: int, h: int, m: int, s: int) -> datetime:
    return datetime(year, month, day, h, m, s, tzinfo=UTC)


# ─── basic snapshot ──────────────────────────────────────────────────────────


def test_aggregate_batch_produces_one_bar_per_second() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [
        Tick(
            time=base + timedelta(milliseconds=100 * i),
            symbol="ES",
            last_price=100.0 + i,
            last_volume=1.0,
        )
        for i in range(5)
    ]
    # All within the same second
    df = _ticks_to_df(ticks)
    agg = TickAggregator()
    bars = agg.aggregate_batch(df)

    assert bars.schema == pl.Schema(BAR_SCHEMA)
    assert bars.height == 1
    row = bars.row(0, named=True)
    assert row["time"] == base
    assert row["symbol"] == "ES"
    assert row["timeframe"] == Timeframe.S1.value
    assert row["open"] == 100.0
    assert row["high"] == 104.0
    assert row["low"] == 100.0
    assert row["close"] == 104.0
    assert row["volume"] == 5.0
    assert row["tick_count"] == 5


def test_aggregate_batch_uses_last_price_when_present() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    # bid/ask 100/101 mid would be 100.5, but last_price=99 → use last_price
    ticks = [
        Tick(time=base, symbol="ES", bid=100.0, ask=101.0, last_price=99.0, last_volume=2.0),
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    assert bars.row(0, named=True)["open"] == 99.0


def test_aggregate_batch_falls_back_to_mid_when_no_last_price() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [Tick(time=base, symbol="ES", bid=100.0, ask=101.0)]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    assert bars.row(0, named=True)["open"] == 100.5


def test_aggregate_batch_groups_per_symbol() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [
        Tick(time=base, symbol="ES", last_price=100.0, last_volume=1.0),
        Tick(time=base, symbol="NQ_100", last_price=17500.0, last_volume=1.0),
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks)).sort("symbol")
    assert bars.height == 2
    assert bars["symbol"].to_list() == ["ES", "NQ_100"]


def test_aggregate_batch_buckets_by_floored_second() -> None:
    """Two ticks 500ms apart but spanning a second boundary → two bars."""
    t0 = datetime(2024, 1, 1, 9, 30, 0, 800_000, tzinfo=UTC)
    t1 = datetime(2024, 1, 1, 9, 30, 1, 100_000, tzinfo=UTC)
    ticks = [
        Tick(time=t0, symbol="ES", last_price=100.0, last_volume=1.0),
        Tick(time=t1, symbol="ES", last_price=101.0, last_volume=1.0),
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks)).sort("time")
    assert bars.height == 2
    # Bucket starts are the floor-of-second.
    assert bars["time"].to_list() == [
        _second(2024, 1, 1, 9, 30, 0),
        _second(2024, 1, 1, 9, 30, 1),
    ]


def test_empty_input_returns_empty_bar_dataframe() -> None:
    df = pl.DataFrame(schema=TICK_SCHEMA)
    bars = TickAggregator().aggregate_batch(df)
    assert bars.height == 0
    assert bars.schema == pl.Schema(BAR_SCHEMA)


# ─── NULL propagation ────────────────────────────────────────────────────────


def test_no_volume_anywhere_produces_null_volume_and_null_vwap() -> None:
    """Dukascopy case: ticks have bid/ask but no last_volume → volume/vwap NULL,
    OHLC + tick_count populated."""
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [
        Tick(time=base + timedelta(milliseconds=100 * i), symbol="ES", bid=100.0 + i, ask=100.5 + i)
        for i in range(3)
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    row = bars.row(0, named=True)
    assert row["volume"] is None
    assert row["vwap"] is None
    assert row["tick_count"] == 3
    # OHLC still computed from mid price
    assert row["open"] == 100.25
    assert row["close"] == 102.25
    assert row["high"] == 102.25
    assert row["low"] == 100.25


def test_partial_volume_sums_only_known_and_marks_unknown_as_null() -> None:
    """If volume is set on some ticks but not others, we cannot honestly sum —
    output volume must be NULL (volume aggregation is a hard contract)."""
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [
        Tick(time=base, symbol="ES", last_price=100.0, last_volume=1.0),
        Tick(time=base + timedelta(milliseconds=300), symbol="ES", last_price=101.0),  # no vol
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    row = bars.row(0, named=True)
    assert row["volume"] is None
    assert row["vwap"] is None
    assert row["tick_count"] == 2


def test_aggressor_side_populated_for_all_ticks_gives_buy_sell_volumes() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [
        Tick(time=base, symbol="ES", last_price=100.0, last_volume=2.0, aggressor_side="buy"),
        Tick(
            time=base + timedelta(milliseconds=100),
            symbol="ES",
            last_price=100.0,
            last_volume=3.0,
            aggressor_side="sell",
        ),
        Tick(
            time=base + timedelta(milliseconds=200),
            symbol="ES",
            last_price=100.0,
            last_volume=1.0,
            aggressor_side="buy",
        ),
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    row = bars.row(0, named=True)
    assert row["volume"] == 6.0
    assert row["buy_volume"] == 3.0  # 2 + 1
    assert row["sell_volume"] == 3.0


def test_aggressor_side_partial_makes_buy_sell_null() -> None:
    """Strict policy per CLAUDE.md: any missing aggressor_side → both NULL."""
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [
        Tick(time=base, symbol="ES", last_price=100.0, last_volume=2.0, aggressor_side="buy"),
        Tick(
            time=base + timedelta(milliseconds=100), symbol="ES", last_price=100.0, last_volume=3.0
        ),  # missing
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    row = bars.row(0, named=True)
    assert row["volume"] == 5.0
    assert row["buy_volume"] is None
    assert row["sell_volume"] is None


def test_vwap_is_volume_weighted_mean_of_price() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    # price 100 vol 1, price 200 vol 4 → VWAP = (100 + 800) / 5 = 180
    ticks = [
        Tick(time=base, symbol="ES", last_price=100.0, last_volume=1.0),
        Tick(
            time=base + timedelta(milliseconds=100), symbol="ES", last_price=200.0, last_volume=4.0
        ),
    ]
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    row = bars.row(0, named=True)
    assert isclose(row["vwap"], 180.0)


# ─── Hypothesis property tests ──────────────────────────────────────────────


@st.composite
def _well_formed_ticks_in_one_second(draw: st.DrawFn) -> list[Tick]:
    n = draw(st.integers(min_value=1, max_value=50))
    base = _second(2024, 1, 1, 9, 30, 0)
    prices = draw(
        st.lists(
            st.floats(min_value=1.0, max_value=1e5, allow_nan=False, allow_infinity=False),
            min_size=n,
            max_size=n,
        )
    )
    vols = draw(
        st.lists(
            st.floats(min_value=0.1, max_value=1e4, allow_nan=False, allow_infinity=False),
            min_size=n,
            max_size=n,
        )
    )
    ticks = []
    for i, (price, vol) in enumerate(zip(prices, vols, strict=True)):
        ticks.append(
            Tick(
                time=base + timedelta(microseconds=i * 1000),
                symbol="X",
                last_price=price,
                last_volume=vol,
            )
        )
    return ticks


@given(_well_formed_ticks_in_one_second())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=50)
def test_property_ohlc_invariants(ticks: list[Tick]) -> None:
    """For any well-formed tick stream within one second:
    * high == max(prices), low == min(prices)
    * open == first price, close == last price
    * tick_count == len(ticks)
    * volume == sum(volumes)
    * vwap within [low, high]
    """
    df = _ticks_to_df(ticks)
    bars = TickAggregator().aggregate_batch(df)
    assert bars.height == 1
    row = bars.row(0, named=True)

    prices = [t.last_price for t in ticks]
    vols = [t.last_volume for t in ticks]
    assert all(p is not None for p in prices)
    assert all(v is not None for v in vols)

    assert isclose(row["open"], prices[0])
    assert isclose(row["close"], prices[-1])
    assert isclose(row["high"], max(prices))  # type: ignore[type-var]
    assert isclose(row["low"], min(prices))  # type: ignore[type-var]
    assert row["tick_count"] == len(ticks)
    assert isclose(row["volume"], sum(vols))  # type: ignore[arg-type]
    # VWAP within [low, high] allowing for tiny float rounding in Polars'
    # aggregation arithmetic (~1 ULP at typical price magnitudes).
    eps = max(abs(row["high"]), abs(row["low"])) * 1e-12
    assert row["low"] - eps <= row["vwap"] <= row["high"] + eps


@given(_well_formed_ticks_in_one_second())
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None, max_examples=30)
def test_property_high_ge_low_and_ohlc_bounded(ticks: list[Tick]) -> None:
    bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    row = bars.row(0, named=True)
    assert row["high"] >= row["low"]
    assert row["high"] >= row["open"]
    assert row["high"] >= row["close"]
    assert row["low"] <= row["open"]
    assert row["low"] <= row["close"]


# ─── Bar dataclass round-trip ────────────────────────────────────────────────


def test_iter_bars_returns_bar_objects() -> None:
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = [Tick(time=base, symbol="ES", last_price=100.0, last_volume=1.0)]
    bars_df = TickAggregator().aggregate_batch(_ticks_to_df(ticks))
    bars = list(TickAggregator.iter_bars(bars_df))
    assert len(bars) == 1
    assert isinstance(bars[0], Bar)
    assert bars[0].symbol == "ES"
    assert bars[0].open == 100.0


# ─── Incremental aggregator ──────────────────────────────────────────────────


def test_incremental_equivalent_to_batch() -> None:
    """Feeding the same ticks one by one must yield the same bars as the batch path."""
    base = _second(2024, 1, 1, 9, 30, 0)
    ticks = []
    # Two seconds worth of data.
    for s in range(2):
        for i in range(5):
            ticks.append(
                Tick(
                    time=base + timedelta(seconds=s, milliseconds=100 * i),
                    symbol="ES",
                    last_price=100.0 + s + 0.1 * i,
                    last_volume=1.0,
                )
            )

    batch_bars = TickAggregator().aggregate_batch(_ticks_to_df(ticks)).sort("time")

    agg = TickAggregator.incremental("ES")
    emitted: list[Bar] = []
    for t in ticks:
        bar = agg.update(t)
        if bar is not None:
            emitted.append(bar)
    final = agg.close()
    if final is not None:
        emitted.append(final)

    assert len(emitted) == batch_bars.height
    for bar, row in zip(emitted, batch_bars.iter_rows(named=True), strict=True):
        assert bar.time == row["time"]
        assert bar.symbol == row["symbol"]
        assert isclose(bar.open, row["open"])
        assert isclose(bar.high, row["high"])
        assert isclose(bar.low, row["low"])
        assert isclose(bar.close, row["close"])
        assert (bar.volume is None and row["volume"] is None) or isclose(
            bar.volume,  # type: ignore[arg-type]
            row["volume"],
        )
        assert bar.tick_count == row["tick_count"]


def test_incremental_emits_on_second_rollover() -> None:
    agg = TickAggregator.incremental("ES")
    t0 = _second(2024, 1, 1, 9, 30, 0)
    t1 = _second(2024, 1, 1, 9, 30, 1)
    assert agg.update(Tick(time=t0, symbol="ES", last_price=100.0, last_volume=1.0)) is None
    bar = agg.update(Tick(time=t1, symbol="ES", last_price=101.0, last_volume=1.0))
    assert bar is not None
    assert bar.time == t0
    assert bar.close == 100.0


def test_incremental_rejects_foreign_symbol() -> None:
    agg = TickAggregator.incremental("ES")
    with pytest.raises(ValueError, match="symbol mismatch"):
        agg.update(Tick(time=_second(2024, 1, 1, 9, 30, 0), symbol="NQ_100", last_price=1.0))


def test_incremental_rejects_non_monotonic_time() -> None:
    agg = TickAggregator.incremental("ES")
    t0 = _second(2024, 1, 1, 9, 30, 5)
    agg.update(Tick(time=t0, symbol="ES", last_price=100.0))
    with pytest.raises(ValueError, match="non-monotonic"):
        agg.update(Tick(time=t0 - timedelta(seconds=1), symbol="ES", last_price=100.0))
