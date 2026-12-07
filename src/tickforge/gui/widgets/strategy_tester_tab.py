"""Strategy-Tester tab — backtest run configuration UI.

Sits in :class:`BottomTabs` under "Strategy Tester". Hosts the input
side of a backtest run:

* Symbol picker
* Timeframe combo
* Start / end date editors (UTC, defaults to last 30 days)
* Strategy combo (filled from the discovery registry)
* Auto-generated :class:`ParameterEditor` for the selected strategy
* "Run Backtest" button + progress bar + status label

Owns *no* engine state and does no I/O. Emits ``runRequested(payload)``
when the user clicks Run; :class:`MainWindow` is the listener and
orchestrates bar-fetch + thread spawn + result wiring. The tab is
re-used between runs — after :meth:`set_run_state` reports completion,
the user can edit and re-run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from tickforge.data.types import Timeframe
from tickforge.gui.theme import colors
from tickforge.gui.widgets.forms import left_aligned
from tickforge.gui.widgets.parameter_editor import ParameterEditor
from tickforge.strategy.base import Strategy

__all__ = ["RunRequest", "RunState", "StrategyTesterTab"]


class RunState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RunRequest:
    """Payload of the ``runRequested`` signal — bars-less RunConfig.

    The bars are fetched by the host (async via BarRepository) once it
    sees this request; we keep that I/O out of the tab so the tab
    itself is purely synchronous.
    """

    symbol: str
    timeframe: Timeframe
    start: datetime
    end: datetime
    strategy_cls: type[Strategy]
    params: dict[str, Any]
    slippage_ticks: int = 0
    commission_per_contract: float = 0.0


# Timeframe options exposed in the tab. S1 isn't a callback timeframe
# (engine rejects it) and we don't ship a sub-second display anyway.
_TF_OPTIONS: tuple[Timeframe, ...] = (Timeframe.M1, Timeframe.M5, Timeframe.M15)


_PRESETS: tuple[tuple[str, int], ...] = (("1W", 7), ("1M", 30), ("3M", 91), ("1Y", 365))


def _to_qdt(value: datetime) -> QDateTime:
    # `QDateTime` has no Python-datetime overload; round-trip through ISO.
    return QDateTime.fromString(value.strftime("%Y-%m-%dT%H:%M:%S"), Qt.DateFormat.ISODate)


class StrategyTesterTab(QWidget):
    """The Strategy-Tester input panel.

    Signals
    -------
    ``runRequested(RunRequest)`` — user clicked Run with valid inputs.
    """

    runRequested = Signal(object)  # noqa: N815 — Qt signal convention

    def __init__(self, parent: QWidget | None = None) -> None:  # noqa: PLR0915
        super().__init__(parent)
        self._strategies: dict[str, type[Strategy]] = {}
        self._params_editor: ParameterEditor | None = None
        self._state: RunState = RunState.IDLE

        outer = QVBoxLayout(self)
        outer.setContentsMargins(11, 11, 11, 11)
        outer.setSpacing(8)

        # Symbol and timeframe are chosen in the top bar; these combos only
        # carry the value into the RunRequest.
        self._symbol_combo = QComboBox(self)
        self._symbol_combo.setVisible(False)
        self._tf_combo = QComboBox(self)
        self._tf_combo.setVisible(False)
        for tf in _TF_OPTIONS:
            self._tf_combo.addItem(tf.value, tf)
        self._tf_combo.setCurrentText(Timeframe.M5.value)

        outer.addWidget(self._heading("Strategy"))
        self._strategy_combo = QComboBox(self)
        self._strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)
        outer.addWidget(self._strategy_combo)

        # ─── period ──────────────────────────────────────────────────────
        outer.addWidget(self._heading("Period"))
        end_default = datetime.now(UTC).replace(microsecond=0)
        start_default = end_default - timedelta(days=30)
        self._start_edit = QDateTimeEdit(_to_qdt(start_default), self)
        self._end_edit = QDateTimeEdit(_to_qdt(end_default), self)
        dates = left_aligned(QFormLayout())
        for label, edit in (("From", self._start_edit), ("To", self._end_edit)):
            edit.setDisplayFormat("yyyy-MM-dd")
            edit.setCalendarPopup(True)
            dates.addRow(label, edit)
        outer.addLayout(dates)

        self._data_end: datetime | None = None
        self._data_start: datetime | None = None
        self._preset_buttons: dict[str, QPushButton] = {}
        presets = QHBoxLayout()
        presets.setSpacing(4)
        for text, days in _PRESETS:
            button = QPushButton(text, self)
            button.setProperty("preset", True)
            button.setEnabled(False)
            button.clicked.connect(lambda _checked=False, d=days: self._apply_preset(d))
            self._preset_buttons[text] = button
            presets.addWidget(button)
        outer.addLayout(presets)
        self._data_label = QLabel("", self)
        self._data_label.setProperty("secondary", True)
        self._data_label.setWordWrap(True)
        outer.addWidget(self._data_label)

        # ─── run ─────────────────────────────────────────────────────────
        self._run_btn = QPushButton("Run Backtest", self)
        self._run_btn.setProperty("primary", True)
        self._run_btn.setMinimumHeight(36)
        self._run_btn.clicked.connect(self._on_run_clicked)
        outer.addWidget(self._run_btn)

        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setVisible(False)
        outer.addWidget(self._progress)
        self._status_label = QLabel("", self)
        self._status_label.setWordWrap(True)
        outer.addWidget(self._status_label)

        # ─── parameters + costs ──────────────────────────────────────────
        outer.addWidget(self._heading("Parameters"))
        self._params_box = QWidget(self)
        self._params_layout = left_aligned(QFormLayout(self._params_box))
        self._params_layout.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._params_box)

        outer.addWidget(self._heading("Costs"))
        costs = left_aligned(QFormLayout())
        self._slippage_spin = QSpinBox(self)
        self._slippage_spin.setRange(0, 100)
        costs.addRow("Slippage (ticks)", self._slippage_spin)
        self._commission_spin = QDoubleSpinBox(self)
        self._commission_spin.setRange(0.0, 1000.0)
        self._commission_spin.setDecimals(2)
        costs.addRow("Commission / contract", self._commission_spin)
        outer.addLayout(costs)
        outer.addStretch(1)

    def _heading(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setProperty("label", True)
        return label

    def set_symbol(self, symbol: str) -> None:
        self._symbol_combo.setCurrentText(symbol)

    def set_timeframe(self, timeframe: Timeframe) -> None:
        self._tf_combo.setCurrentText(timeframe.value)

    def set_data_range(self, first: datetime | None, last: datetime | None) -> None:
        """Show what is stored and preselect the most recent month of it."""
        self._data_start, self._data_end = first, last
        for button in self._preset_buttons.values():
            button.setEnabled(last is not None)
        if first is None or last is None:
            self._data_label.setText("No data stored for this symbol.")
            return
        self._data_label.setText(f"Data: {first:%Y-%m-%d} to {last:%Y-%m-%d}")
        self._apply_preset(30)

    def _apply_preset(self, days: int) -> None:
        if self._data_start is None or self._data_end is None:
            return
        # The end is exclusive: use the midnight after the last stored bar.
        end = self._data_end.replace(hour=0, minute=0, second=0, microsecond=0)
        end += timedelta(days=1)
        first_day = self._data_start.replace(hour=0, minute=0, second=0, microsecond=0)
        self._end_edit.setDateTime(_to_qdt(end))
        self._start_edit.setDateTime(_to_qdt(max(first_day, end - timedelta(days=days))))

    def set_symbols(self, symbols: list[str]) -> None:
        current = self._symbol_combo.currentText() or None
        self._symbol_combo.clear()
        self._symbol_combo.addItems(symbols)
        if current and current in symbols:
            self._symbol_combo.setCurrentText(current)

    def set_strategies(self, strategies: dict[str, type[Strategy]]) -> None:
        self._strategies = dict(strategies)
        self._strategy_combo.clear()
        for name in self._strategies:
            self._strategy_combo.addItem(name)

    def set_run_state(self, state: RunState, message: str = "") -> None:
        self._state = state
        if state is RunState.RUNNING:
            self._run_btn.setEnabled(False)
            self._progress.setVisible(True)
            self._progress.setValue(0)
            self._status_label.setText(message or "Running…")
            self._status_label.setStyleSheet(f"color: {colors.accent_primary};")
        elif state is RunState.DONE:
            self._run_btn.setEnabled(True)
            self._progress.setVisible(False)
            self._status_label.setText(message or "Done")
            self._status_label.setStyleSheet(f"color: {colors.bullish};")
        elif state is RunState.FAILED:
            self._run_btn.setEnabled(True)
            self._progress.setVisible(False)
            self._status_label.setText(message or "Failed")
            self._status_label.setStyleSheet(f"color: {colors.bearish};")
        else:  # IDLE
            self._run_btn.setEnabled(True)
            self._progress.setVisible(False)
            self._status_label.setText(message)
            self._status_label.setStyleSheet(f"color: {colors.text_secondary};")

    def set_progress(self, percent: int) -> None:
        self._progress.setValue(max(0, min(100, percent)))

    def set_progress_detail(self, processed: int, total: int, eta_seconds: float) -> None:
        """Update the status label with "Bar X/Y (Z%) — ETA Z min".

        Called from the BacktestRunner's progressDetail signal. The
        progress bar itself is driven by ``set_progress`` (legacy
        percent signal); this method only formats the text so we can
        evolve the wording without touching the bar.
        """
        if total <= 0:
            return
        pct = (100 * processed) // total
        if eta_seconds < 0:
            eta_str = "ETA --"
        elif eta_seconds < 60:
            eta_str = f"ETA {int(eta_seconds)}s"
        else:
            eta_str = f"ETA {int(eta_seconds / 60)}m"
        self._status_label.setText(f"Bar {processed:,} / {total:,} ({pct}%) — {eta_str}")

    @property
    def run_state(self) -> RunState:
        return self._state

    # ─── internal ────────────────────────────────────────────────────────

    def _on_strategy_changed(self, _idx: int) -> None:
        name = self._strategy_combo.currentText()
        cls = self._strategies.get(name)
        if self._params_editor is not None:
            self._params_editor.deleteLater()
            self._params_editor = None
        while self._params_layout.rowCount():
            self._params_layout.removeRow(0)
        if cls is None:
            return
        editor = ParameterEditor(cls)
        self._params_editor = editor
        self._params_layout.addRow(editor)

    def select_strategy(self, name: str) -> None:
        self._strategy_combo.setCurrentText(name)

    def costs(self) -> tuple[int, float]:
        """Current (slippage ticks, commission per contract) inputs."""
        return self._slippage_spin.value(), self._commission_spin.value()

    def _on_run_clicked(self) -> None:
        symbol = self._symbol_combo.currentText()
        if not symbol:
            self.set_run_state(RunState.FAILED, "Pick a symbol first.")
            return

        tf_text = self._tf_combo.currentText()
        tf = next((t for t in _TF_OPTIONS if t.value == tf_text), Timeframe.M5)

        # `dateTime().toPython()` returns a naive `datetime`; we treat
        # the picker as UTC throughout the app.
        start_py: datetime = self._start_edit.dateTime().toPython()  # type: ignore[assignment]
        end_py: datetime = self._end_edit.dateTime().toPython()  # type: ignore[assignment]
        start = start_py.replace(tzinfo=UTC)
        end = end_py.replace(tzinfo=UTC)
        if end <= start:
            self.set_run_state(RunState.FAILED, "End must be after start.")
            return

        strat_name = self._strategy_combo.currentText()
        cls = self._strategies.get(strat_name)
        if cls is None:
            self.set_run_state(RunState.FAILED, "Pick a strategy (none discovered yet).")
            return

        params: dict[str, Any] = {}
        if self._params_editor is not None:
            params = dict(self._params_editor.values())

        self.set_run_state(RunState.RUNNING, "Loading bars…")
        self.runRequested.emit(
            RunRequest(
                slippage_ticks=self._slippage_spin.value(),
                commission_per_contract=self._commission_spin.value(),
                symbol=symbol,
                timeframe=tf,
                start=start,
                end=end,
                strategy_cls=cls,
                params=params,
            )
        )
