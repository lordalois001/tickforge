"""Shared fixtures for indicator tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tickforge.data.types import Bar, Timeframe


def make_bars(
    closes: list[float],
    *,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    volumes: list[float | None] | None = None,
    timeframe: Timeframe = Timeframe.M1,
) -> list[Bar]:
    """Build a list of Bars from a closes series for testing.

    Open = close for each bar (flat-bar approximation); highs/lows default
    to close ± 0.5; volume defaults to None unless provided.
    """
    base = datetime(2024, 1, 1, 9, 30, tzinfo=UTC)
    bars: list[Bar] = []
    for i, c in enumerate(closes):
        bars.append(
            Bar(
                time=base + timedelta(seconds=i * timeframe.seconds),
                symbol="X",
                timeframe=timeframe,
                open=c,
                high=(highs[i] if highs is not None else c + 0.5),
                low=(lows[i] if lows is not None else c - 0.5),
                close=c,
                volume=(volumes[i] if volumes is not None else None),
                tick_count=1,
            )
        )
    return bars
