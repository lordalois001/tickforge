"""Tests for `tickforge.data.types`."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import polars as pl
import pytest
from hypothesis import given
from hypothesis import strategies as st

from tickforge.data.types import (
    BAR_SCHEMA,
    TICK_SCHEMA,
    AssetClass,
    Bar,
    SymbolInfo,
    Tick,
    Timeframe,
)

# ─── Timeframe ───────────────────────────────────────────────────────────────


def test_timeframe_seconds() -> None:
    assert Timeframe.S1.seconds == 1
    assert Timeframe.M1.seconds == 60
    assert Timeframe.M5.seconds == 300
    assert Timeframe.M15.seconds == 900


def test_timeframe_from_seconds_roundtrips() -> None:
    for tf in Timeframe:
        assert Timeframe.from_seconds(tf.seconds) is tf


def test_timeframe_from_seconds_unknown_raises() -> None:
    with pytest.raises(ValueError, match="No Timeframe matches"):
        Timeframe.from_seconds(7)


def test_timeframe_str_value_is_human_readable() -> None:
    # Used as the `timeframe` column in BAR_SCHEMA — must round-trip via string.
    assert str(Timeframe.M5) == "5m"
    assert str(Timeframe.S1) == "1s"


# ─── Tick ────────────────────────────────────────────────────────────────────


def test_tick_is_frozen_and_slotted() -> None:
    t = Tick(time=datetime(2024, 1, 1, tzinfo=UTC), symbol="NQ_100", bid=100.0, ask=100.5)
    with pytest.raises(dataclasses.FrozenInstanceError):
        t.bid = 99.0  # type: ignore[misc]
    # slots=True means no __dict__
    assert not hasattr(t, "__dict__")


def test_tick_minimal_construction() -> None:
    # Some sources may only fill time + symbol on a malformed tick — we still want
    # the dataclass to instantiate. Filtering happens in the aggregator.
    t = Tick(time=datetime(2024, 1, 1, tzinfo=UTC), symbol="NQ_100")
    assert t.bid is None
    assert t.ask is None
    assert t.last_price is None
    assert t.aggressor_side is None


def test_tick_full_construction() -> None:
    t = Tick(
        time=datetime(2024, 1, 1, 12, 0, 0, tzinfo=UTC),
        symbol="ES",
        bid=4500.25,
        ask=4500.50,
        last_price=4500.50,
        last_volume=3.0,
        bid_volume=12.0,
        ask_volume=8.0,
        aggressor_side="buy",
    )
    assert t.aggressor_side == "buy"


# ─── Bar ─────────────────────────────────────────────────────────────────────


def test_bar_is_frozen_and_slotted() -> None:
    b = Bar(
        time=datetime(2024, 1, 1, tzinfo=UTC),
        symbol="NQ_100",
        timeframe=Timeframe.S1,
        open=100.0,
        high=101.0,
        low=99.5,
        close=100.5,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        b.close = 101.0  # type: ignore[misc]
    assert not hasattr(b, "__dict__")


def test_bar_optional_fields_default_to_none() -> None:
    b = Bar(
        time=datetime(2024, 1, 1, tzinfo=UTC),
        symbol="NQ_100",
        timeframe=Timeframe.S1,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
    )
    assert b.volume is None
    assert b.tick_count is None
    assert b.buy_volume is None
    assert b.sell_volume is None
    assert b.vwap is None


# ─── SymbolInfo ──────────────────────────────────────────────────────────────


def test_symbol_info_defaults() -> None:
    s = SymbolInfo(
        symbol="EUR_USD",
        asset_class=AssetClass.FOREX,
        tick_size=0.00001,
        tick_value=1.0,
    )
    assert s.currency == "USD"
    assert s.description is None


def test_symbol_info_is_frozen() -> None:
    s = SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.tick_size = 0.5  # type: ignore[misc]


# ─── AssetClass ──────────────────────────────────────────────────────────────


def test_asset_class_values_match_db_column() -> None:
    # Migration 0001 comment says: future|forex|equity|crypto|index
    expected = {"future", "forex", "equity", "crypto", "index"}
    assert {ac.value for ac in AssetClass} == expected


# ─── Polars schemas ──────────────────────────────────────────────────────────


def test_tick_schema_has_all_dataclass_fields() -> None:
    field_names = {f.name for f in dataclasses.fields(Tick)}
    assert field_names == set(TICK_SCHEMA.keys())


def test_bar_schema_has_all_dataclass_fields() -> None:
    field_names = {f.name for f in dataclasses.fields(Bar)}
    assert field_names == set(BAR_SCHEMA.keys())


def test_tick_schema_accepts_empty_dataframe() -> None:
    df = pl.DataFrame(schema=TICK_SCHEMA)
    assert df.height == 0
    assert df.schema == pl.Schema(TICK_SCHEMA)


def test_bar_schema_accepts_empty_dataframe() -> None:
    df = pl.DataFrame(schema=BAR_SCHEMA)
    assert df.height == 0
    assert df.schema == pl.Schema(BAR_SCHEMA)


def test_tick_dataframe_round_trip_via_schema() -> None:
    rows = [
        {
            "time": datetime(2024, 1, 1, 10, 0, 0, tzinfo=UTC),
            "symbol": "NQ_100",
            "bid": 17500.0,
            "ask": 17500.25,
            "last_price": None,
            "last_volume": None,
            "bid_volume": 1.0,
            "ask_volume": 2.0,
            "aggressor_side": None,
        }
    ]
    df = pl.DataFrame(rows, schema=TICK_SCHEMA)
    assert df.schema == pl.Schema(TICK_SCHEMA)
    assert df["symbol"][0] == "NQ_100"


# ─── Hypothesis property tests ──────────────────────────────────────────────


@st.composite
def _tick_kwargs(draw: st.DrawFn) -> dict[str, object]:
    return {
        "time": draw(st.datetimes(min_value=datetime(2020, 1, 1), max_value=datetime(2030, 1, 1))),
        "symbol": draw(st.sampled_from(["NQ_100", "ES", "EUR_USD", "BTC_USD"])),
        "bid": draw(
            st.one_of(st.none(), st.floats(min_value=0.0001, max_value=1e6, allow_nan=False))
        ),
        "ask": draw(
            st.one_of(st.none(), st.floats(min_value=0.0001, max_value=1e6, allow_nan=False))
        ),
        "last_price": draw(
            st.one_of(st.none(), st.floats(min_value=0.0001, max_value=1e6, allow_nan=False))
        ),
        "last_volume": draw(
            st.one_of(st.none(), st.floats(min_value=0.0, max_value=1e6, allow_nan=False))
        ),
        "bid_volume": draw(
            st.one_of(st.none(), st.floats(min_value=0.0, max_value=1e6, allow_nan=False))
        ),
        "ask_volume": draw(
            st.one_of(st.none(), st.floats(min_value=0.0, max_value=1e6, allow_nan=False))
        ),
        "aggressor_side": draw(st.sampled_from([None, "buy", "sell"])),
    }


@given(_tick_kwargs())
def test_tick_construction_with_arbitrary_inputs(kwargs: dict[str, object]) -> None:
    """Any combination of None/value across optional fields must instantiate cleanly."""
    # Add UTC tz to drawn naive datetime
    time = kwargs["time"]
    assert isinstance(time, datetime)
    kwargs["time"] = time.replace(tzinfo=UTC)
    tick = Tick(**kwargs)  # type: ignore[arg-type]
    # Frozen — assignments must fail
    with pytest.raises(dataclasses.FrozenInstanceError):
        tick.bid = 1.0  # type: ignore[misc]


@given(seconds=st.sampled_from([1, 60, 300, 900]))
def test_timeframe_seconds_property_roundtrip(seconds: int) -> None:
    tf = Timeframe.from_seconds(seconds)
    assert tf.seconds == seconds
