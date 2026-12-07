"""Tests for `tickforge.backtest.event_log`."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from tickforge.backtest.event_log import (
    Event,
    EventLog,
    EventLogFlushStrategy,
    EventType,
)


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, s, tzinfo=UTC)


# ─── EventType enum ─────────────────────────────────────────────────────────


def test_event_type_covers_phase_2_kinds() -> None:
    assert {e.value for e in EventType} == {
        "bar_close",
        "order_placed",
        "order_filled",
        "order_cancelled",
        "order_sl_tp_updated",
        "bracket_submitted",
        "indicator_value",
        "strategy_log",
    }


# ─── Event ──────────────────────────────────────────────────────────────────


def test_event_is_frozen() -> None:
    e = Event(time=_t(), type=EventType.BAR_CLOSE, data={"foo": 1})
    with pytest.raises(dataclasses.FrozenInstanceError):
        e.type = EventType.ORDER_FILLED  # type: ignore[misc]


# ─── EventLog basic ─────────────────────────────────────────────────────────


def test_empty_event_log_is_iterable_and_empty() -> None:
    log = EventLog()
    assert list(log) == []
    assert len(log) == 0


def test_append_appends_in_order() -> None:
    log = EventLog()
    log.append(Event(time=_t(0), type=EventType.BAR_CLOSE, data={"i": 0}))
    log.append(Event(time=_t(1), type=EventType.ORDER_PLACED, data={"i": 1}))
    log.append(Event(time=_t(2), type=EventType.ORDER_FILLED, data={"i": 2}))
    assert len(log) == 3
    assert [e.data["i"] for e in log] == [0, 1, 2]


def test_log_helper_methods_build_events() -> None:
    log = EventLog()
    log.bar_close(_t(0), {"symbol": "ES", "timeframe": "1m"})
    log.order_placed(_t(1), {"order_id": 5})
    log.order_filled(_t(2), {"order_id": 5, "price": 100.0})
    log.order_cancelled(_t(3), {"order_id": 6})
    log.order_sl_tp_updated(
        _t(4),
        {"parent_id": 7, "child_id": 8, "kind": "sl", "old": 99.0, "new": 99.5},
    )
    log.strategy_log(_t(5), {"msg": "rebalance"})
    log.indicator_value(_t(6), {"name": "rsi", "value": 65.0})
    assert [e.type for e in log] == [
        EventType.BAR_CLOSE,
        EventType.ORDER_PLACED,
        EventType.ORDER_FILLED,
        EventType.ORDER_CANCELLED,
        EventType.ORDER_SL_TP_UPDATED,
        EventType.STRATEGY_LOG,
        EventType.INDICATOR_VALUE,
    ]


def test_order_sl_tp_updated_roundtrips_through_jsonl(tmp_path: Path) -> None:
    log = EventLog()
    log.order_sl_tp_updated(
        _t(0),
        {"parent_id": 1, "child_id": 3, "kind": "tp", "old": 105.0, "new": 107.5},
    )
    path = tmp_path / "modify.jsonl"
    log.to_jsonl(path)
    line = json.loads(path.read_text(encoding="utf-8").strip())
    assert line["type"] == "order_sl_tp_updated"
    assert line["data"]["kind"] == "tp"
    assert line["data"]["old"] == 105.0
    assert line["data"]["new"] == 107.5


def test_order_sl_tp_updated_roundtrips_through_parquet(tmp_path: Path) -> None:
    log = EventLog()
    log.order_sl_tp_updated(
        _t(0),
        {"parent_id": 1, "child_id": 2, "kind": "sl", "old": 95.0, "new": 96.5},
    )
    path = tmp_path / "modify.parquet"
    log.to_parquet(path)
    df = pl.read_parquet(path)
    assert df["type"].to_list() == ["order_sl_tp_updated"]
    payload = json.loads(df["data"][0])
    assert payload["kind"] == "sl"
    assert payload["new"] == 96.5


def test_log_is_truly_append_only_no_pop_or_clear() -> None:
    log = EventLog()
    assert not hasattr(log, "pop")
    assert not hasattr(log, "clear")
    assert not hasattr(log, "remove")


# ─── filter / by_type ───────────────────────────────────────────────────────


def test_filter_by_type_returns_only_matching() -> None:
    log = EventLog()
    log.bar_close(_t(0), {})
    log.order_placed(_t(1), {})
    log.bar_close(_t(2), {})
    log.order_filled(_t(3), {})

    bar_closes = list(log.filter_by_type(EventType.BAR_CLOSE))
    assert len(bar_closes) == 2
    assert all(e.type is EventType.BAR_CLOSE for e in bar_closes)


# ─── flush strategy ─────────────────────────────────────────────────────────


def test_default_flush_strategy_is_at_end() -> None:
    log = EventLog()
    assert log.flush_strategy is EventLogFlushStrategy.AT_END


def test_flush_strategy_streaming_not_implemented() -> None:
    """Streaming is a forward-compatible hook only; constructing with it
    raises until someone needs it (YAGNI)."""
    with pytest.raises(NotImplementedError, match="streaming"):
        EventLog(flush_strategy=EventLogFlushStrategy.STREAMING)


# ─── persistence ────────────────────────────────────────────────────────────


def test_to_jsonl_roundtrip_preserves_events(tmp_path: Path) -> None:
    log = EventLog()
    log.bar_close(_t(0), {"symbol": "ES", "open": 100.0})
    log.order_filled(_t(1), {"order_id": 1, "price": 100.5})
    path = tmp_path / "events.jsonl"
    log.to_jsonl(path)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["type"] == "bar_close"
    assert first["data"]["symbol"] == "ES"
    assert first["time"] == "2024-01-01T09:30:00+00:00"


def test_to_jsonl_empty_log_writes_empty_file(tmp_path: Path) -> None:
    log = EventLog()
    path = tmp_path / "empty.jsonl"
    log.to_jsonl(path)
    assert path.exists()
    assert path.read_text(encoding="utf-8") == ""


def test_to_parquet_roundtrip(tmp_path: Path) -> None:
    log = EventLog()
    log.bar_close(_t(0), {"symbol": "ES"})
    log.order_filled(_t(1), {"order_id": 1, "price": 100.0})
    path = tmp_path / "events.parquet"
    log.to_parquet(path)
    df = pl.read_parquet(path)
    assert df.height == 2
    assert "time" in df.columns
    assert "type" in df.columns
    assert df["type"].to_list() == ["bar_close", "order_filled"]


def test_to_parquet_empty_writes_schema_only(tmp_path: Path) -> None:
    log = EventLog()
    path = tmp_path / "empty.parquet"
    log.to_parquet(path)
    df = pl.read_parquet(path)
    assert df.height == 0
    assert set(df.columns) == {"time", "type", "data"}
