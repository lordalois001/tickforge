"""Front-month selection for the futures CSV import."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl

from tickforge.data.futures_import import front_month_bars

_MINUTE_NS = 60 * 1_000_000_000
_T0 = int(datetime(2025, 3, 10, tzinfo=UTC).timestamp()) * 1_000_000_000


def _rows(expiry: int, volumes: list[int], price: float) -> list[dict[str, object]]:
    return [
        {
            "window_start": _T0 + day * 1440 * _MINUTE_NS,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": float(volume),
            "transactions": 1,
            "dollar_volume": price * volume,
            "session_end_date": f"2025-03-{10 + day}",
            "expiry": expiry,
        }
        for day, volume in enumerate(volumes)
    ]


def test_rolls_one_session_after_the_volume_moves_and_never_back() -> None:
    near = _rows(202503, [100, 10, 100, 5], price=1.0)
    far = _rows(202506, [10, 100, 10, 100], price=2.0)

    bars = front_month_bars(pl.DataFrame(near + far), "MNQ")

    # Day 2 still uses the near contract; from day 3 on the far one stays.
    assert bars["close"].to_list() == [1.0, 1.0, 2.0, 2.0]
    assert bars["time"][0] == datetime(2025, 3, 10, tzinfo=UTC)
