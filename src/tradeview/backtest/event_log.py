"""Backtest event log.

Per `docs/backtest-semantics.md` → "Event log": append-only, in-memory by
default, with `to_jsonl` and `to_parquet` sinks for replay (Phase 5) and
post-hoc analysis.

The log is intentionally a write-only collection from the engine's
perspective — there is no `pop`, `clear`, or `remove`. That makes it impossible
to retroactively rewrite history, which is the entire point of an event log.

`flush_strategy` is a forward-compatible knob: only `AT_END` is implemented in
Phase 2 (the engine flushes via `to_jsonl` / `to_parquet` after the run).
`STREAMING` is reserved for a later phase when long-running backtests need
incremental persistence; constructing with it raises `NotImplementedError`
today (YAGNI).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import polars as pl

__all__ = [
    "Event",
    "EventLog",
    "EventLogFlushStrategy",
    "EventType",
]


class EventType(StrEnum):
    BAR_CLOSE = "bar_close"
    ORDER_PLACED = "order_placed"
    ORDER_FILLED = "order_filled"
    ORDER_CANCELLED = "order_cancelled"
    ORDER_SL_TP_UPDATED = "order_sl_tp_updated"
    BRACKET_SUBMITTED = "bracket_submitted"
    INDICATOR_VALUE = "indicator_value"
    STRATEGY_LOG = "strategy_log"


class EventLogFlushStrategy(StrEnum):
    AT_END = "at_end"
    STREAMING = "streaming"  # reserved; not implemented in Phase 2


@dataclass(frozen=True, slots=True)
class Event:
    time: datetime
    type: EventType
    data: dict[str, Any]


class EventLog:
    """Append-only sequence of `Event`s with persistence sinks.

    Iteration order matches append order. Sub-views (`filter_by_type`) yield
    copies; the underlying list is private.
    """

    def __init__(
        self,
        *,
        flush_strategy: EventLogFlushStrategy = EventLogFlushStrategy.AT_END,
    ) -> None:
        if flush_strategy is EventLogFlushStrategy.STREAMING:
            raise NotImplementedError(
                "streaming flush strategy is reserved for a future phase; "
                "use AT_END (default) and call to_jsonl / to_parquet after the run"
            )
        self._events: list[Event] = []
        self._flush_strategy = flush_strategy

    @property
    def flush_strategy(self) -> EventLogFlushStrategy:
        return self._flush_strategy

    def __iter__(self) -> Iterator[Event]:
        return iter(self._events)

    def __len__(self) -> int:
        return len(self._events)

    def append(self, event: Event) -> None:
        self._events.append(event)

    # ─── convenience builders ───────────────────────────────────────────

    def bar_close(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.BAR_CLOSE, data=data))

    def order_placed(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.ORDER_PLACED, data=data))

    def order_filled(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.ORDER_FILLED, data=data))

    def order_cancelled(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.ORDER_CANCELLED, data=data))

    def order_sl_tp_updated(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.ORDER_SL_TP_UPDATED, data=data))

    def bracket_submitted(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.BRACKET_SUBMITTED, data=data))

    def indicator_value(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.INDICATOR_VALUE, data=data))

    def strategy_log(self, time: datetime, data: dict[str, Any]) -> None:
        self.append(Event(time=time, type=EventType.STRATEGY_LOG, data=data))

    # ─── views ──────────────────────────────────────────────────────────

    def filter_by_type(self, type_: EventType) -> Iterable[Event]:
        return [e for e in self._events if e.type is type_]

    # ─── sinks ──────────────────────────────────────────────────────────

    def to_jsonl(self, path: Path | str) -> None:
        """Write one JSON object per line. Empty log → empty file."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as f:
            for e in self._events:
                f.write(
                    json.dumps(
                        {
                            "time": e.time.isoformat(),
                            "type": e.type.value,
                            "data": e.data,
                        },
                        default=str,
                    )
                )
                f.write("\n")

    def to_parquet(self, path: Path | str) -> None:
        """Write as a 3-column parquet (time, type, data-as-JSON-string).

        `data` is serialised to JSON because each event type has a different
        payload schema; a typed parquet column per event type is overkill for
        Phase 5 replay needs.
        """
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "time": e.time,
                "type": e.type.value,
                "data": json.dumps(e.data, default=str),
            }
            for e in self._events
        ]
        schema: dict[str, pl.DataType] = {
            "time": pl.Datetime("us", "UTC"),
            "type": pl.Utf8(),
            "data": pl.Utf8(),
        }
        df = pl.DataFrame(rows, schema=schema)
        df.write_parquet(p)
