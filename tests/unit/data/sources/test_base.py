"""Tests for `tradeview.data.sources.base.DataSource` Protocol."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import polars as pl
import pytest

from tradeview.data.sources.base import DataSource
from tradeview.data.types import TICK_SCHEMA, AssetClass, SymbolInfo, Tick


class _FakeSource:
    """Minimal in-memory DataSource for protocol-conformance testing."""

    name = "fake"

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        return SymbolInfo(
            symbol=symbol,
            asset_class=AssetClass.FUTURE,
            tick_size=0.25,
            tick_value=5.0,
        )

    async def stream_ticks(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[Tick]:
        yield Tick(time=start, symbol=symbol, bid=1.0, ask=1.5)

    async def stream_ticks_batch(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> AsyncIterator[pl.DataFrame]:
        yield pl.DataFrame(
            [
                {
                    "time": start,
                    "symbol": symbol,
                    "bid": 1.0,
                    "ask": 1.5,
                    "last_price": None,
                    "last_volume": None,
                    "bid_volume": None,
                    "ask_volume": None,
                    "aggressor_side": None,
                }
            ],
            schema=TICK_SCHEMA,
        )


def test_fake_source_satisfies_protocol_at_runtime() -> None:
    src: DataSource = _FakeSource()
    assert isinstance(src, DataSource)
    assert src.name == "fake"


@pytest.mark.asyncio
async def test_stream_ticks_yields_tick_objects() -> None:
    src = _FakeSource()
    start = datetime(2024, 1, 1, tzinfo=UTC)
    end = datetime(2024, 1, 2, tzinfo=UTC)
    ticks = [t async for t in src.stream_ticks("ES", start, end)]
    assert len(ticks) == 1
    assert ticks[0].symbol == "ES"
    assert ticks[0].time == start


@pytest.mark.asyncio
async def test_stream_ticks_batch_yields_dataframes_matching_schema() -> None:
    src = _FakeSource()
    start = datetime(2024, 1, 1, tzinfo=UTC)
    end = datetime(2024, 1, 2, tzinfo=UTC)
    batches = [df async for df in src.stream_ticks_batch("ES", start, end)]
    assert len(batches) == 1
    assert batches[0].schema == pl.Schema(TICK_SCHEMA)


@pytest.mark.asyncio
async def test_symbol_info_returns_symbolinfo() -> None:
    src = _FakeSource()
    info = await src.symbol_info("ES")
    assert info.symbol == "ES"
    assert info.asset_class == AssetClass.FUTURE


def test_object_missing_methods_is_not_a_datasource() -> None:
    class Incomplete:
        name = "broken"

    assert not isinstance(Incomplete(), DataSource)
