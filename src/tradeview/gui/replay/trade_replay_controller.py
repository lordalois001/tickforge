"""Per-trade replay state machine (Phase 5c Part 2).

While :class:`ReplayController` plays a whole backtest, this one zooms into
a single :class:`Trade`: a small window of 1-second bars centred around
entry → exit, with the **forming** higher-timeframe bar updating per 1s
tick and the SL / TP levels animating as the strategy modifies them.

Why a separate class and not a subclass of ``ReplayController``: the two
state machines share their *shape* (idx, speed, playing/paused) but
nothing of their *substance*. ``ReplayController`` exposes equity-curve
slices, trade lists, and primary-timeframe bars; ``TradeReplayController``
exposes a forming higher-TF bar and a pair of SL/TP timelines. They
overlap in the playback API but neither can be reduced to the other
without contortion, so they live as siblings under
``tradeview.gui.replay``.

Inputs (via :class:`TradeReplayConfig`):

* ``trade`` — the Trade being replayed.
* ``s1_bars`` — the **already-sliced** 1s bars for the replay window. The
  caller (MainWindow) is responsible for selecting an appropriate window
  (typically ``[entry.time - lead, exit.time + buffer]``).
* ``higher_timeframe`` — the timeframe whose forming bar this controller
  animates (usually the strategy's primary TF).
* ``sl_history`` / ``tp_history`` — chronologically ordered ``(time, price)``
  pairs. ``[0]`` is the initial bracket value at submit time; subsequent
  entries reflect ``ORDER_SL_TP_UPDATED`` events. Either list can be
  empty (no SL / TP, or no recorded initial value).

Signals (intersect with ``ReplayController`` where shape matches):

* ``tickChanged(int)`` — new index into the 1s window.
* ``playStateChanged(bool)`` — play↔pause transitions.
* ``replayFinished()`` — playback ran off the end.
* ``loaded(int)`` — emitted once after :meth:`load`, with the total
  1s-bar count of the window.
* ``formingBarChanged(object)`` — the new forming higher-TF :class:`Bar`
  *or* ``None`` if no bucket exists yet for the window's first 1s bar.
* ``slLevelChanged(float, object)`` — new SL price + the timestamp at
  which it became the active value (i.e. the timestamp of the matching
  history entry).
* ``tpLevelChanged(float, object)`` — same shape for the TP.

Look-ahead: ``formingBarChanged`` is only ever derived from
``s1_bars[: current_idx + 1]``. The forming-bar's ``close`` is always the
*last completed* 1s tick — never future data. Hypothesis property test
guards this in ``tests/unit/gui/replay/test_trade_replay_controller.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal

from tradeview.backtest.types import Trade
from tradeview.data.aggregation.bar_builder import BarBuilder
from tradeview.data.types import Bar, Timeframe
from tradeview.gui.replay.controller import ReplaySpeed

__all__ = [
    "TradeReplayConfig",
    "TradeReplayController",
]


@dataclass(frozen=True, slots=True)
class TradeReplayConfig:
    """Inputs the controller needs to drive a single-trade replay."""

    trade: Trade
    s1_bars: Sequence[Bar]
    higher_timeframe: Timeframe
    sl_history: Sequence[tuple[datetime, float]] = field(default=())
    tp_history: Sequence[tuple[datetime, float]] = field(default=())

    def __post_init__(self) -> None:
        if self.higher_timeframe is Timeframe.S1:
            raise ValueError(
                "higher_timeframe must be > S1 (S1 is the playback atom, not a callback timeframe)"
            )
        # Histories must be chronologically ordered — the controller relies
        # on the first entry being the earliest known value.
        for label, hist in (("sl_history", self.sl_history), ("tp_history", self.tp_history)):
            for i in range(1, len(hist)):
                if hist[i][0] < hist[i - 1][0]:
                    raise ValueError(
                        f"{label}: entries must be sorted ascending by time; "
                        f"found {hist[i - 1][0]} before {hist[i][0]} at position {i}"
                    )


class TradeReplayController(QObject):
    """Playback state machine for a single :class:`Trade`."""

    tickChanged = Signal(int)  # noqa: N815 — Qt signal convention
    playStateChanged = Signal(bool)  # noqa: N815
    replayFinished = Signal()  # noqa: N815
    loaded = Signal(int)
    formingBarChanged = Signal(object)  # noqa: N815 — Bar | None
    slLevelChanged = Signal(float, object)  # noqa: N815 — price, time (datetime)
    tpLevelChanged = Signal(float, object)  # noqa: N815

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)

        self._config: TradeReplayConfig | None = None
        self._builder: BarBuilder | None = None
        # Higher-TF bars that have *closed* during the replay window so
        # far. Charts can render them as historical solid candles while
        # the forming bar lives in `_forming_bar`.
        self._closed_higher_tf_bars: list[Bar] = []
        self._forming_bar: Bar | None = None

        self._idx: int = 0
        # Largest 1s bar index already pushed into the builder. ``-1`` is
        # the "nothing pushed yet" sentinel that load() / _rewind_to()
        # reset to.
        self._pushed_up_to: int = -1
        self._speed: ReplaySpeed = ReplaySpeed.ONE
        # `_ms_per_tick` overrides the speed-enum's interval when not
        # None — gives the GUI a stepless slider over the play rate
        # without having to enumerate ReplaySpeed values. The two are
        # mutually exclusive (whichever was set last wins).
        self._ms_per_tick: int | None = None
        self._playing: bool = False

        # Latest SL / TP values pushed via signals; None means "no value
        # active yet" (e.g. timestamp before the first history entry).
        self._current_sl: tuple[float, datetime] | None = None
        self._current_tp: tuple[float, datetime] | None = None

    # ─── loading ─────────────────────────────────────────────────────────

    def load(self, config: TradeReplayConfig) -> None:
        self._timer.stop()
        self._config = config

        symbol = config.s1_bars[0].symbol if config.s1_bars else config.trade.entry.symbol
        self._builder = BarBuilder(symbol=symbol, timeframe=config.higher_timeframe)
        self._closed_higher_tf_bars = []
        self._forming_bar = None
        self._current_sl = None
        self._current_tp = None
        self._idx = 0
        self._playing = False

        self.loaded.emit(len(config.s1_bars))
        # Drive an initial advance so widgets receive a starting state.
        self._advance_to(0)
        self.playStateChanged.emit(False)

    # ─── state read API ──────────────────────────────────────────────────

    @property
    def total_bars(self) -> int:
        return len(self._config.s1_bars) if self._config is not None else 0

    @property
    def current_idx(self) -> int:
        return self._idx

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def speed(self) -> ReplaySpeed:
        return self._speed

    @property
    def trade(self) -> Trade | None:
        return self._config.trade if self._config is not None else None

    @property
    def forming_bar(self) -> Bar | None:
        return self._forming_bar

    @property
    def closed_higher_tf_bars(self) -> list[Bar]:
        return list(self._closed_higher_tf_bars)

    @property
    def current_sl(self) -> tuple[float, datetime] | None:
        return self._current_sl

    @property
    def current_tp(self) -> tuple[float, datetime] | None:
        return self._current_tp

    def current_time(self) -> datetime:
        if self._config is None or not self._config.s1_bars:
            return datetime.min
        return self._config.s1_bars[self._idx].time

    # ─── playback controls ──────────────────────────────────────────────

    def play(self) -> None:
        if self._playing or self._config is None or not self._config.s1_bars:
            return
        if self._idx >= len(self._config.s1_bars) - 1:
            # At end → restart from the window's start (and rebuild
            # forming-bar state).
            self._rewind_to(0)
        self._playing = True
        self._timer.start(self._effective_interval_ms())
        self.playStateChanged.emit(True)

    def pause(self) -> None:
        if not self._playing:
            return
        self._timer.stop()
        self._playing = False
        self.playStateChanged.emit(False)

    def stop(self) -> None:
        """Stop playback and rewind to the window's first 1s bar."""
        if self._config is None:
            return
        was_playing = self._playing
        self._timer.stop()
        self._playing = False
        self._rewind_to(0)
        if was_playing:
            self.playStateChanged.emit(False)

    def step_forward(self) -> None:
        if self._playing or self._config is None or not self._config.s1_bars:
            return
        if self._idx >= len(self._config.s1_bars) - 1:
            return
        self._advance_to(self._idx + 1)
        if self._idx == len(self._config.s1_bars) - 1:
            self.replayFinished.emit()

    def seek(self, idx: int) -> None:
        if self._config is None or not self._config.s1_bars:
            return
        new_idx = max(0, min(idx, len(self._config.s1_bars) - 1))
        if new_idx == self._idx:
            return
        if new_idx > self._idx:
            self._advance_to(new_idx)
        else:
            # Backwards seek: rebuild from scratch up to new_idx. The
            # BarBuilder isn't time-reversible and this controller is
            # small-window by construction, so a fresh walk is cheap.
            self._rewind_to(new_idx)

    def set_speed(self, speed: ReplaySpeed) -> None:
        if speed is self._speed and self._ms_per_tick is None:
            return
        self._speed = speed
        self._ms_per_tick = None
        if self._playing:
            self._timer.stop()
            self._timer.start(self._effective_interval_ms())

    def set_ms_per_tick(self, ms: int) -> None:
        """Override the play-rate with an explicit ms-per-tick value.

        Clamped to [16, 5000] — 16 ms keeps the redraw budget at ~60 Hz,
        5000 ms (5 s/tick) is slower than any sensible UI speed-slider
        bottom. Calling :meth:`set_speed` resets to enum-based pacing.
        """
        clamped = max(16, min(5000, ms))
        if self._ms_per_tick == clamped:
            return
        self._ms_per_tick = clamped
        if self._playing:
            self._timer.stop()
            self._timer.start(self._effective_interval_ms())

    @property
    def ms_per_tick(self) -> int | None:
        return self._ms_per_tick

    def _effective_interval_ms(self) -> int:
        return self._ms_per_tick if self._ms_per_tick is not None else self._speed.interval_ms

    def _bars_per_tick(self) -> int:
        # With a custom ms-per-tick the user expects "1 bar per tick" —
        # the speed-enum's bars_per_tick (≥1 only for HUNDRED/MAX) is
        # ignored.
        if self._ms_per_tick is not None:
            return 1
        return self._speed.bars_per_tick

    # ─── internal ────────────────────────────────────────────────────────

    def _on_tick(self) -> None:
        if self._config is None:
            return
        end = len(self._config.s1_bars) - 1
        if end < 0:
            self._timer.stop()
            return
        new_idx = self._idx + self._bars_per_tick()
        if new_idx >= end:
            self._advance_to(end)
            self._timer.stop()
            self._playing = False
            self.playStateChanged.emit(False)
            self.replayFinished.emit()
            return
        self._advance_to(new_idx)

    def _rewind_to(self, target_idx: int) -> None:
        """Reset BarBuilder + closed-bars + SL/TP state and re-advance to
        `target_idx`. Used for stop() and backwards-seek."""
        assert self._config is not None
        symbol = (
            self._config.s1_bars[0].symbol
            if self._config.s1_bars
            else self._config.trade.entry.symbol
        )
        self._builder = BarBuilder(symbol=symbol, timeframe=self._config.higher_timeframe)
        self._closed_higher_tf_bars = []
        self._forming_bar = None
        self._current_sl = None
        self._current_tp = None
        self._idx = 0
        self._pushed_up_to = -1
        self._advance_to(target_idx)

    def _advance_to(self, target_idx: int) -> None:
        """Push 1s bars from ``_pushed_up_to + 1`` through ``target_idx``
        into the builder, then refresh forming-bar + SL/TP state and emit
        ``tickChanged``."""
        assert self._config is not None
        assert self._builder is not None
        s1_bars = self._config.s1_bars
        if not s1_bars:
            return
        for i in range(self._pushed_up_to + 1, target_idx + 1):
            closed = self._builder.push_bar(s1_bars[i])
            if closed is not None:
                self._closed_higher_tf_bars.append(closed)
        self._pushed_up_to = max(self._pushed_up_to, target_idx)
        self._idx = target_idx
        self._update_forming_and_levels()
        self.tickChanged.emit(self._idx)

    def _update_forming_and_levels(self) -> None:
        """Refresh the forming bar (emit if changed) and walk the SL/TP
        timelines up to the current bar's close (emit on each new active
        value)."""
        assert self._config is not None
        assert self._builder is not None

        forming = self._builder.current()
        # Emit forming-bar updates every tick — the chart wants to redraw
        # the in-flight candle continuously, not only when its OHLC
        # changes. We bound this naturally by the 1s tick cadence.
        self._forming_bar = forming
        self.formingBarChanged.emit(forming)

        cutoff_time = self._config.s1_bars[self._idx].time

        sl_latest = _latest_le(self._config.sl_history, cutoff_time)
        if sl_latest is not None:
            new_value = (sl_latest[1], sl_latest[0])
            if self._current_sl != new_value:
                self._current_sl = new_value
                self.slLevelChanged.emit(sl_latest[1], sl_latest[0])

        tp_latest = _latest_le(self._config.tp_history, cutoff_time)
        if tp_latest is not None:
            new_value = (tp_latest[1], tp_latest[0])
            if self._current_tp != new_value:
                self._current_tp = new_value
                self.tpLevelChanged.emit(tp_latest[1], tp_latest[0])


def _latest_le(
    history: Sequence[tuple[datetime, float]],
    cutoff_time: datetime,
) -> tuple[datetime, float] | None:
    """Latest history entry whose time is ≤ `cutoff_time`, or None if all
    entries are after the cutoff (or the history is empty)."""
    latest: tuple[datetime, float] | None = None
    for t, price in history:
        if t > cutoff_time:
            break
        latest = (t, price)
    return latest
