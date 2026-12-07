"""Replay control strip — Play/Pause/Stop, Step, Speed combo, Timeline slider.

Owns no playback state — it's a pure View over a :class:`ReplayController`.
The widget connects controller signals on construction so the buttons /
slider mirror the controller's current state even if it was modified
from elsewhere (keyboard shortcut, command palette, programmatic seek).

Designed so :class:`StrategyTesterTab` can drop it under the chart
area without further wiring; the controller is the only argument it
needs.
"""

from __future__ import annotations

import qtawesome as qta
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QWidget,
)

from tickforge.gui.replay.controller import ReplayController, ReplaySpeed
from tickforge.gui.replay.trade_replay_controller import TradeReplayController
from tickforge.gui.theme import colors

__all__ = ["ReplayControls"]


class ReplayControls(QWidget):
    """Mounts under the chart pane and drives a :class:`ReplayController`."""

    exitTradeReplayRequested = Signal()  # noqa: N815 — Qt signal convention
    """Emitted when the user clicks the "Exit Replay" button (only visible
    while in Trade-Replay-Mode, Phase 5c Part 2). MainWindow handles the
    teardown — restoring the full-backtest replay surface."""

    def __init__(  # noqa: PLR0915 — one composed widget tree, kept inline for readability
        self,
        controller: ReplayController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctrl = controller

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)

        # ─── transport buttons ──────────────────────────────────────────
        icon_color = colors.text_primary
        self._play_btn = QPushButton(self)
        self._play_btn.setFlat(True)
        self._play_btn.setToolTip("Play / Pause (Space)")
        self._play_btn.setIcon(qta.icon("mdi.play", color=icon_color))
        self._play_btn.setIconSize(self._play_btn.iconSize())
        self._play_btn.clicked.connect(self._on_play_pause_clicked)
        layout.addWidget(self._play_btn)

        self._stop_btn = QPushButton(self)
        self._stop_btn.setFlat(True)
        self._stop_btn.setToolTip("Stop (rewind to start)")
        self._stop_btn.setIcon(qta.icon("mdi.stop", color=icon_color))
        self._stop_btn.clicked.connect(self._ctrl.stop)
        layout.addWidget(self._stop_btn)

        self._step_btn = QPushButton(self)
        self._step_btn.setFlat(True)
        self._step_btn.setToolTip("Step one bar forward")
        self._step_btn.setIcon(qta.icon("mdi.step-forward", color=icon_color))
        self._step_btn.clicked.connect(self._ctrl.step_forward)
        layout.addWidget(self._step_btn)

        # ─── speed combo ────────────────────────────────────────────────
        self._speed_combo = QComboBox(self)
        for speed in ReplaySpeed:
            self._speed_combo.addItem(speed.label, speed)
        self._speed_combo.setCurrentText(self._ctrl.speed.label)
        self._speed_combo.currentIndexChanged.connect(self._on_speed_changed)
        layout.addWidget(self._speed_combo)

        # ─── timeline slider ────────────────────────────────────────────
        self._slider = QSlider(Qt.Orientation.Horizontal, self)
        self._slider.setMinimum(0)
        self._slider.setMaximum(0)
        # Tracking off → only commit on release/keypress; drag preview
        # is still visible because we connect sliderMoved separately.
        self._slider.setTracking(True)
        self._slider.valueChanged.connect(self._on_slider_value_changed)
        layout.addWidget(self._slider, 1)

        # ─── time label ─────────────────────────────────────────────────
        self._time_label = QLabel("—", self)
        self._time_label.setStyleSheet(
            f"color: {colors.text_secondary}; font-family: 'JetBrains Mono';"
        )
        self._time_label.setMinimumWidth(150)
        self._time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._time_label)

        # ─── Exit Replay button (Trade-Replay-Mode only) ────────────────
        self._exit_replay_btn = QPushButton("Exit Replay", self)
        self._exit_replay_btn.setToolTip("Return to the full-backtest replay view")
        self._exit_replay_btn.clicked.connect(self.exitTradeReplayRequested)
        self._exit_replay_btn.hide()
        layout.addWidget(self._exit_replay_btn)

        # ─── wire controller -> view ────────────────────────────────────
        self._ctrl.loaded.connect(self._on_loaded)
        self._ctrl.tickChanged.connect(self._on_tick_changed_full)
        self._ctrl.playStateChanged.connect(self._on_play_state_changed)
        # Internal guard so we don't echo slider-driven seeks back into
        # the slider while we're already programmatically updating it.
        self._suppress_slider_signal = False
        # Track which controller's state is shown — `set_trade_replay_*`
        # toggles this so the full-replay tickChanged doesn't fight the
        # trade-replay updates for slider/label ownership.
        self._trade_replay_mode = False
        # Trade-Replay controller (set by MainWindow on enter); speed
        # combo + slider seeks route here while `_trade_replay_mode`
        # is active.
        self._trade_ctrl: TradeReplayController | None = None

    # ─── controller → view ──────────────────────────────────────────────

    def _on_loaded(self, total: int) -> None:
        self._slider.setMaximum(max(0, total - 1))
        self._slider.setValue(0)

    def _on_tick_changed_full(self, idx: int) -> None:
        """Full-replay tickChanged → slider/label, but ignored while
        Trade-Replay-Mode owns the surface."""
        if self._trade_replay_mode:
            return
        self._on_tick_changed(idx)

    def _on_tick_changed(self, idx: int) -> None:
        self._suppress_slider_signal = True
        try:
            self._slider.setValue(idx)
        finally:
            self._suppress_slider_signal = False
        if self._ctrl.total_bars:
            t = self._ctrl.current_time().strftime("%Y-%m-%d %H:%M:%S")
            self._time_label.setText(f"{t}  ({idx + 1}/{self._ctrl.total_bars})")
        else:
            self._time_label.setText("—")

    def _on_play_state_changed(self, playing: bool) -> None:
        glyph = "mdi.pause" if playing else "mdi.play"
        self._play_btn.setIcon(qta.icon(glyph, color=colors.text_primary))

    # ─── view → controller ──────────────────────────────────────────────

    def _active_ctrl(self) -> ReplayController | TradeReplayController:
        if self._trade_replay_mode and self._trade_ctrl is not None:
            return self._trade_ctrl
        return self._ctrl

    def _on_play_pause_clicked(self) -> None:
        ctrl = self._active_ctrl()
        if ctrl.is_playing:
            ctrl.pause()
        else:
            ctrl.play()

    def _on_speed_changed(self, _idx: int) -> None:
        # Read by text — same QVariant round-trip caveat as TradeListView.
        label = self._speed_combo.currentText()
        for speed in ReplaySpeed:
            if speed.label == label:
                self._active_ctrl().set_speed(speed)
                return

    def _on_slider_value_changed(self, value: int) -> None:
        if self._suppress_slider_signal:
            return
        self._active_ctrl().seek(value)

    # ─── Trade-Replay-Mode visibility toggle (Phase 5c Part 2) ───────────

    def set_trade_replay_mode(
        self,
        active: bool,
        *,
        trade_ctrl: TradeReplayController | None = None,
    ) -> None:
        """Show/hide the Exit Replay button and route the speed combo +
        slider to the trade controller while active.

        Called by MainWindow on enter (`active=True, trade_ctrl=ctrl`)
        and exit (`active=False`)."""
        self._exit_replay_btn.setVisible(active)
        self._trade_replay_mode = active
        self._trade_ctrl = trade_ctrl if active else None
        if not active:
            # Restore the full-replay state into the slider+label.
            self._on_tick_changed(self._ctrl.current_idx)

    def set_trade_replay_position(self, *, time_str: str, idx: int, total: int) -> None:
        """While in Trade-Replay-Mode, MainWindow drives this from the
        ``TradeReplayController``'s ``tickChanged`` so the slider /
        time label reflect the *trade* replay, not the stale full-
        replay state."""
        self._suppress_slider_signal = True
        try:
            self._slider.setMaximum(max(0, total - 1))
            self._slider.setValue(idx)
        finally:
            self._suppress_slider_signal = False
        self._time_label.setText(f"{time_str}  ({idx + 1}/{total})")
