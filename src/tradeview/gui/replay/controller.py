"""Playback state machine for a finished :class:`BacktestResult`.

The controller does **not** re-run the strategy. The backtest already
ran once and produced an event-log + equity-curve + trades. The replay
just exposes "where are we in time?" as a single state — the
``current_idx`` into the primary-timeframe bar sequence — and lets
widgets bind to ``tickChanged`` to refresh their slice of the data.

Forward-step and direct seek are O(1). **Backwards-step is not
implemented in Phase 5**: it would require either snapshotting the
strategy state per bar (memory) or re-running from the start
(latency). The forward-replay + seek-to-arbitrary-idx combination
covers every UX need the spec describes ("step bar forward", "scrub
timeline"); reverse replay is a Phase-6+ concern.

Speed mapping (timer interval x bars-per-tick) was chosen so that the
UI tick rate stays ≥ 60 Hz at every speed — bars per tick scale up
instead of the timer interval shrinking below 16 ms. This keeps the
chart redraw smooth even at MAX speed and lets us comfortably exceed
the 1000 bars/sec target from the Phase-5 validation spec.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from PySide6.QtCore import QObject, QTimer, Signal

from tradeview.backtest.engine import BacktestResult
from tradeview.backtest.types import Trade
from tradeview.data.types import Bar

__all__ = ["ReplayController", "ReplaySpeed", "ReplayState"]


class ReplaySpeed(Enum):
    """Playback speed.

    Values are ``(timer_interval_ms, bars_per_tick)``. At slow speeds we
    keep one bar per tick and slow the timer; at fast speeds we cap the
    timer at 16 ms (~60 Hz, smooth redraw) and scale bars per tick.
    """

    HALF = (2000, 1)
    ONE = (1000, 1)
    TWO = (500, 1)
    FIVE = (200, 1)
    TEN = (100, 1)
    HUNDRED = (16, 16)  # ~1000 bars/sec
    MAX = (16, 200)  # ~12 500 bars/sec, capped by the redraw budget

    @property
    def interval_ms(self) -> int:
        return self.value[0]

    @property
    def bars_per_tick(self) -> int:
        return self.value[1]

    @property
    def label(self) -> str:
        return {
            ReplaySpeed.HALF: "0.5x",
            ReplaySpeed.ONE: "1x",
            ReplaySpeed.TWO: "2x",
            ReplaySpeed.FIVE: "5x",
            ReplaySpeed.TEN: "10x",
            ReplaySpeed.HUNDRED: "100x",
            ReplaySpeed.MAX: "Max",
        }[self]


@dataclass(frozen=True, slots=True)
class ReplayState:
    """Read-only snapshot of the controller at one moment in time.

    Widgets use this to update their views without each one separately
    re-deriving the same slices from the BacktestResult.
    """

    current_idx: int
    current_time: datetime
    is_playing: bool
    speed: ReplaySpeed
    total_bars: int


class ReplayController(QObject):
    """Owns playback state and emits :pyattr:`tickChanged` as time advances.

    Lifecycle: construct → :meth:`load` → :meth:`play` / :meth:`seek` /
    :meth:`step_forward` / :meth:`pause` / :meth:`stop`. Re-loading
    with a fresh result is allowed and resets the state.

    Signals
    -------
    ``tickChanged(int)`` — fires whenever ``current_idx`` changes, with
        the new index. Wide receiver set (chart marker overlay, equity
        pane, trade list, metrics view).
    ``playStateChanged(bool)`` — fires on play↔pause transitions.
    ``replayFinished()`` — fires when playback runs off the end of the
        bar sequence (does *not* fire on pause/stop).
    ``loaded(int)`` — fires once after a successful :meth:`load`, with
        the total bar count. Widgets that pre-size their X-axis or
        slider range listen here.
    """

    tickChanged = Signal(int)  # noqa: N815 — Qt signal convention
    playStateChanged = Signal(bool)  # noqa: N815
    replayFinished = Signal()  # noqa: N815
    loaded = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)

        self._bars: Sequence[Bar] = ()
        self._equity_times: list[datetime] = []
        self._equity_values: list[float] = []
        self._trades: list[Trade] = []
        self._result: BacktestResult | None = None

        self._idx: int = 0
        self._speed: ReplaySpeed = ReplaySpeed.ONE
        self._playing: bool = False

    # ─── loading / reset ─────────────────────────────────────────────────

    def load(self, *, result: BacktestResult, bars: Sequence[Bar]) -> None:
        """Bind a fresh backtest result and bar sequence.

        ``bars`` are the **primary-timeframe** bars (M5 by default), not
        the 1s bars the engine consumed. The replay scrubs by primary
        bar; equity lookup translates the bar's close time back into a
        position in the engine's per-second equity curve.
        """
        self._timer.stop()
        self._result = result
        self._bars = bars
        # Materialise equity curve as parallel lists for O(log N)
        # bisect lookups; pulling these out of polars on every tick
        # would be ~10x slower at 100x replay speed.
        eq = result.equity_curve
        if eq.height > 0:
            self._equity_times = eq["time"].to_list()
            self._equity_values = eq["equity"].to_list()
        else:
            self._equity_times = []
            self._equity_values = []
        self._trades = list(result.trades)
        self._idx = 0
        self._playing = False
        self.loaded.emit(len(self._bars))
        self.tickChanged.emit(self._idx)
        self.playStateChanged.emit(False)

    # ─── state read API ──────────────────────────────────────────────────

    @property
    def state(self) -> ReplayState:
        return ReplayState(
            current_idx=self._idx,
            current_time=self.current_time(),
            is_playing=self._playing,
            speed=self._speed,
            total_bars=len(self._bars),
        )

    @property
    def total_bars(self) -> int:
        return len(self._bars)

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
    def result(self) -> BacktestResult | None:
        return self._result

    @property
    def bars(self) -> Sequence[Bar]:
        return self._bars

    def current_time(self) -> datetime:
        """Time of the bar at ``current_idx``. Returns ``datetime.min``
        on an empty replay so callers can format it without crashing."""
        if not self._bars:
            return datetime.min
        return self._bars[self._idx].time

    def _bar_close_time(self, idx: int) -> datetime:
        """End-of-bar timestamp = bar.time + timeframe.seconds.

        The engine writes equity samples at the *close* of each 1s bar
        (open time + 1 s), so when the replay sits at primary-bar idx,
        equity samples up to the primary-bar's close are "visible".
        Same convention for trade exits: ``exit.time`` is always a
        close-aligned moment, so ``<= close_time`` is the inclusive
        cut.
        """
        bar = self._bars[idx]
        return bar.time + timedelta(seconds=bar.timeframe.seconds)

    def trades_up_to_idx(self, idx: int | None = None) -> list[Trade]:
        """Trades fully closed at-or-before the bar at ``idx``.

        Slices ``self._trades`` by ``exit.time <= current_bar.close``.
        Used by the trade list, metrics view, and trade-marker overlay
        to show only the trades the replay has "seen" so far.
        """
        if not self._bars:
            return []
        i = self._idx if idx is None else idx
        cutoff = self._bar_close_time(i)
        return [t for t in self._trades if t.exit.time <= cutoff]

    def equity_up_to_idx(self, idx: int | None = None) -> tuple[list[datetime], list[float]]:
        """Equity samples from t=0 up to the current bar's close."""
        if not self._bars or not self._equity_times:
            return [], []
        i = self._idx if idx is None else idx
        cutoff = self._bar_close_time(i)
        # bisect_right returns the first index strictly past cutoff;
        # times <= cutoff occupy positions [0, j).
        j = bisect.bisect_right(self._equity_times, cutoff)
        return self._equity_times[:j], self._equity_values[:j]

    # ─── playback controls ──────────────────────────────────────────────

    def play(self) -> None:
        if self._playing or not self._bars:
            return
        if self._idx >= len(self._bars) - 1:
            # At the end; play from start.
            self._idx = 0
            self.tickChanged.emit(self._idx)
        self._playing = True
        self._timer.start(self._speed.interval_ms)
        self.playStateChanged.emit(True)

    def pause(self) -> None:
        if not self._playing:
            return
        self._timer.stop()
        self._playing = False
        self.playStateChanged.emit(False)

    def stop(self) -> None:
        """Stop playback **and** rewind to bar 0."""
        was_playing = self._playing
        self._timer.stop()
        self._playing = False
        self._idx = 0
        if was_playing:
            self.playStateChanged.emit(False)
        self.tickChanged.emit(0)

    def step_forward(self) -> None:
        """Advance one bar without (re)starting playback."""
        if self._playing:
            # In play mode, a manual step is ambiguous — defer to the
            # timer. Caller probably meant to pause first.
            return
        if not self._bars or self._idx >= len(self._bars) - 1:
            return
        self._idx += 1
        self.tickChanged.emit(self._idx)
        if self._idx == len(self._bars) - 1:
            self.replayFinished.emit()

    def seek(self, idx: int) -> None:
        """Jump to ``idx`` (clamped to ``[0, total_bars - 1]``).

        Does not change play state. Replay continues running if it was
        running; otherwise stays paused. Forward-step from the new
        position therefore advances one bar regardless of where we
        seeked from.
        """
        if not self._bars:
            return
        new_idx = max(0, min(idx, len(self._bars) - 1))
        if new_idx == self._idx:
            return
        self._idx = new_idx
        self.tickChanged.emit(self._idx)

    def set_speed(self, speed: ReplaySpeed) -> None:
        if speed is self._speed:
            return
        self._speed = speed
        if self._playing:
            # Restart the timer with the new interval.
            self._timer.stop()
            self._timer.start(speed.interval_ms)

    # ─── internal ────────────────────────────────────────────────────────

    def _on_tick(self) -> None:
        if not self._bars:
            return
        end = len(self._bars) - 1
        new_idx = self._idx + self._speed.bars_per_tick
        if new_idx >= end:
            self._idx = end
            self._timer.stop()
            self._playing = False
            self.tickChanged.emit(self._idx)
            self.playStateChanged.emit(False)
            self.replayFinished.emit()
            return
        self._idx = new_idx
        self.tickChanged.emit(self._idx)
