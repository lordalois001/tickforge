"""Metrics-grid for the Output tab — replay-aware performance report.

Displays the standard Phase-2 metrics (Sharpe, Sortino, MaxDD, Win-Rate,
Profit Factor, Avg Win/Loss, Trade Count, Final Cash) in a two-column
label/value grid. Connect ``ReplayController.tickChanged`` to
:meth:`set_replay_position` and the values update live as the user
scrubs — the slice is always "everything visible up to ``current_idx``"
so the metrics describe the equity / trade subset the user can see.

Recomputing on every tick is O(N) over the trade list and the equity
slice, which is fine — the metrics module is the same code the engine
itself uses at the end of a run, and a 5000-trade backtest still
recomputes in <5 ms. If that ever becomes a hot path we'd cache an
incremental running stat, but YAGNI until then.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import polars as pl
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

from tradeview.backtest.metrics import (
    avg_loss,
    avg_win,
    drawdown_stats,
    max_drawdown,
    profit_factor,
    sharpe,
    sortino,
    win_rate,
)
from tradeview.backtest.types import Trade
from tradeview.gui.theme import colors, fonts

__all__ = ["MetricsView"]


# (display_label, internal_key) — preserves the on-screen order.
_FIELDS: tuple[tuple[str, str], ...] = (
    ("Trades", "num_trades"),
    ("Win rate", "win_rate"),
    ("Profit factor", "profit_factor"),
    ("Avg win", "avg_win"),
    ("Avg loss", "avg_loss"),
    ("Sharpe", "sharpe"),
    ("Sortino", "sortino"),
    ("Max drawdown", "max_drawdown"),
    ("Drawdown duration", "max_drawdown_seconds"),
    ("Final cash", "final_cash"),
)


def _fmt(value: float | int | None, key: str) -> str:  # noqa: PLR0911 — flat dispatch
    if value is None:
        return "—"
    if key == "num_trades":
        return f"{int(value)}"
    if key == "win_rate":
        return f"{value * 100:.1f} %"
    if key in {"profit_factor", "sharpe", "sortino"}:
        return f"{value:.2f}"
    if key == "max_drawdown":
        return f"{value * 100:.2f} %"
    if key == "max_drawdown_seconds":
        total_s = int(value)
        h, rem = divmod(total_s, 3600)
        m, s = divmod(rem, 60)
        return f"{h}h{m:02d}m{s:02d}s"
    if key in {"avg_win", "avg_loss", "final_cash"}:
        sign = "+" if value >= 0 else "-"
        return f"{sign}${abs(value):,.2f}"
    return f"{value}"


class MetricsView(QWidget):
    """Two-column metrics grid bound to a replay cursor."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QGridLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setHorizontalSpacing(22)
        layout.setVerticalSpacing(6)

        label_font = QFont(fonts.body.family, fonts.body.size_px)
        label_font.setWeight(QFont.Weight(fonts.body.weight))
        value_font = QFont(fonts.mono.family, fonts.mono.size_px)
        value_font.setWeight(QFont.Weight.DemiBold)

        self._value_labels: dict[str, QLabel] = {}
        for row, (label_text, key) in enumerate(_FIELDS):
            label = QLabel(label_text, self)
            label.setFont(label_font)
            label.setStyleSheet(f"color: {colors.text_secondary};")
            value = QLabel("—", self)
            value.setFont(value_font)
            value.setStyleSheet(f"color: {colors.text_primary};")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(label, row, 0)
            layout.addWidget(value, row, 1)
            self._value_labels[key] = value
        layout.setRowStretch(layout.rowCount(), 1)

        # Cached full inputs — set once at load time, sliced per tick.
        self._full_curve: pl.DataFrame | None = None
        self._full_trades: list[Trade] = []
        self._equity_times: list[datetime] = []
        self._initial_cash: float = 0.0

    # ─── public API ──────────────────────────────────────────────────────

    def load_result(
        self,
        *,
        equity_curve: pl.DataFrame,
        trades: Sequence[Trade],
        initial_cash: float,
    ) -> None:
        """Bind a finished BacktestResult. Call once per backtest."""
        self._full_curve = equity_curve
        self._full_trades = list(trades)
        self._equity_times = equity_curve["time"].to_list() if equity_curve.height else []
        self._initial_cash = initial_cash
        self._refresh()

    def set_replay_position(self, current_time: datetime) -> None:
        """Update metrics to reflect everything up to ``current_time``."""
        if self._full_curve is None:
            return
        self._refresh(cutoff=current_time)

    def clear(self) -> None:
        self._full_curve = None
        self._full_trades = []
        self._equity_times = []
        for label in self._value_labels.values():
            label.setText("—")

    # ─── internal ────────────────────────────────────────────────────────

    def _refresh(self, *, cutoff: datetime | None = None) -> None:
        if self._full_curve is None:
            return
        if cutoff is None or not self._equity_times:
            curve = self._full_curve
            trades = self._full_trades
        else:
            # Use polars filter — cheaper than reading the whole column
            # back to Python on every tick.
            curve = self._full_curve.filter(pl.col("time") <= cutoff)
            trades = [t for t in self._full_trades if t.exit.time <= cutoff]

        if curve.height == 0:
            for k in self._value_labels:
                self._value_labels[k].setText("—")
            return

        dd = drawdown_stats(curve)
        final_equity = float(curve["equity"][-1])
        values: dict[str, float | int | None] = {
            "num_trades": len(trades),
            "win_rate": win_rate(trades),
            "profit_factor": profit_factor(trades),
            "avg_win": avg_win(trades),
            "avg_loss": avg_loss(trades),
            "sharpe": sharpe(curve),
            "sortino": sortino(curve),
            "max_drawdown": max_drawdown(curve),
            "max_drawdown_seconds": dd.duration_seconds,
            "final_cash": final_equity,
        }
        for key, val in values.items():
            self._value_labels[key].setText(_fmt(val, key))
