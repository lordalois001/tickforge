"""Trade list with filter for the Output tab.

Shows the trades up to the current replay cursor in a sortable table:

* ``▶`` — replay-this-trade play button (Phase 5c Part 2). Click emits
  ``tradeReplayRequested(Trade)``; MainWindow picks it up and switches
  the chart into Trade-Replay mode.
* ``#`` — 1-based index in the original trade order
* ``Entry time`` — UTC, formatted as ``YYYY-MM-DD HH:MM:SS``
* ``Side`` — ``Long`` / ``Short``
* ``Qty``
* ``Entry`` — entry fill price
* ``Exit`` — exit fill price
* ``P&L`` — gross P&L in dollars (net is in the metrics view)
* ``Duration`` — exit.time - entry.time as ``Xh YYm ZZs``

A ``QComboBox`` filter lets the user narrow to All / Profitable / Lossy.
The filter applies *after* the replay-time slice, so "Profitable" at
mid-replay means "trades that closed profitably and are visible at
this replay position", not "trades that will end up profitable".
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum

import qtawesome as qta
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tickforge.backtest.types import OrderSide, Trade
from tickforge.gui.theme import colors

__all__ = ["TradeFilter", "TradeListView"]


class TradeFilter(StrEnum):
    ALL = "All"
    PROFITABLE = "Profitable"
    LOSSY = "Lossy"


_COLUMNS: tuple[str, ...] = (
    "",  # play button
    "#",
    "Entry time",
    "Side",
    "Qty",
    "Entry",
    "Exit",
    "P&L",
    "Duration",
)
_PLAY_COL: int = 0


def _format_duration(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s"


def _format_price(price: float) -> str:
    s = f"{price:.4f}".rstrip("0").rstrip(".")
    return s or "0"


class TradeListView(QWidget):
    """Filterable, replay-cursor-aware trade table."""

    tradeReplayRequested = Signal(object)  # noqa: N815 — Qt signal convention
    """Emitted with the clicked ``Trade`` when the user activates the ▶
    button on a row. The MainWindow listens for this and switches the
    chart into Trade-Replay mode. Payload type: ``Trade`` (declared as
    ``object`` because Qt prefers PyObject-typed signals for non-Qt
    payloads — same convention as ``OptimizerTab.replayRequested``)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        self._count_label = QLabel("0 trades", self)
        self._count_label.setStyleSheet(f"color: {colors.text_secondary};")
        header_row.addWidget(self._count_label)
        header_row.addStretch(1)
        header_row.addWidget(QLabel("Filter:", self))
        self._filter_combo = QComboBox(self)
        for f in TradeFilter:
            self._filter_combo.addItem(f.value, f)
        self._filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        header_row.addWidget(self._filter_combo)
        outer.addLayout(header_row)

        self._table = QTableWidget(0, len(_COLUMNS), self)
        self._table.setHorizontalHeaderLabels(list(_COLUMNS))
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        h = self._table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(_PLAY_COL, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)  # #
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)  # Qty
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)  # Entry time
        self._table.cellClicked.connect(self._on_cell_clicked)
        outer.addWidget(self._table, 1)

        # Cached so single-replace icon construction doesn't allocate
        # every refresh — qta.icon is mildly expensive (renders SVG).
        self._play_icon = qta.icon("mdi.play", color=colors.accent_primary)

        self._full_trades: list[Trade] = []
        self._cutoff: datetime | None = None
        # row-index → Trade map kept in lockstep with `_refresh` so the
        # cellClicked handler can resolve the click back to a Trade
        # without recomputing filters.
        self._row_to_trade: list[Trade] = []

    # ─── public API ──────────────────────────────────────────────────────

    def load_trades(self, trades: Sequence[Trade]) -> None:
        """Bind the complete trade list. The replay cursor slices into
        this; the user-selected filter slices further."""
        self._full_trades = list(trades)
        self._cutoff = None
        self._refresh()

    def set_replay_position(self, current_time: datetime) -> None:
        self._cutoff = current_time
        self._refresh()

    def clear(self) -> None:
        self._full_trades = []
        self._cutoff = None
        self._row_to_trade = []
        self._table.setRowCount(0)
        self._count_label.setText("0 trades")

    @property
    def filter(self) -> TradeFilter:
        # Match by the combo's current text — QComboBox.currentData()
        # round-trips through QVariant in some Qt builds, dropping the
        # enum identity. The visible text is set from `f.value` so it's
        # the authoritative key.
        text = self._filter_combo.currentText()
        for f in TradeFilter:
            if f.value == text:
                return f
        return TradeFilter.ALL

    def set_filter(self, value: TradeFilter) -> None:
        idx = self._filter_combo.findText(value.value)
        if idx >= 0:
            self._filter_combo.setCurrentIndex(idx)

    # ─── internal ────────────────────────────────────────────────────────

    def _on_filter_changed(self, _idx: int) -> None:
        self._refresh()

    def _on_cell_clicked(self, row: int, col: int) -> None:
        if col != _PLAY_COL:
            return
        if 0 <= row < len(self._row_to_trade):
            self.tradeReplayRequested.emit(self._row_to_trade[row])

    def _visible_trades(self) -> list[tuple[int, Trade]]:
        out: list[tuple[int, Trade]] = []
        f = self.filter
        for i, t in enumerate(self._full_trades):
            if self._cutoff is not None and t.exit.time > self._cutoff:
                continue
            if f is TradeFilter.PROFITABLE and t.net_pnl <= 0:
                continue
            if f is TradeFilter.LOSSY and t.net_pnl >= 0:
                continue
            out.append((i + 1, t))
        return out

    def _refresh(self) -> None:
        rows = self._visible_trades()
        self._row_to_trade = [t for _, t in rows]
        self._table.setRowCount(len(rows))
        for r, (number, trade) in enumerate(rows):
            play_item = QTableWidgetItem()
            play_item.setIcon(self._play_icon)
            play_item.setToolTip("Replay this trade")
            play_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(r, _PLAY_COL, play_item)
            self._set_cell(r, 1, str(number))
            self._set_cell(r, 2, trade.entry.time.strftime("%Y-%m-%d %H:%M:%S"))
            side_word = "Long" if trade.side is OrderSide.BUY else "Short"
            self._set_cell(r, 3, side_word)
            self._set_cell(r, 4, str(trade.qty))
            self._set_cell(r, 5, _format_price(trade.entry.price))
            self._set_cell(r, 6, _format_price(trade.exit.price))
            pnl = trade.net_pnl
            pnl_item = QTableWidgetItem(f"{'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}")
            pnl_item.setForeground(QBrush(QColor(colors.bullish if pnl >= 0 else colors.bearish)))
            pnl_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(r, 7, pnl_item)
            self._set_cell(r, 8, _format_duration(trade.duration_seconds))
        self._count_label.setText(f"{len(rows)} trade{'s' if len(rows) != 1 else ''}")

    def _set_cell(self, row: int, col: int, text: str) -> None:
        item = QTableWidgetItem(text)
        # Right-align numeric columns: Qty (4), Entry (5), Exit (6), Duration (8).
        if col in {4, 5, 6, 8}:
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(row, col, item)
