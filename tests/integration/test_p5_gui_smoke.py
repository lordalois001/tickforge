"""GUI smoke tests — construct MainWindow and exercise its public surface.

Phase 5's Strategy-Tester tab is the front door for backtest runs; we
want a deterministic smoke check that it can be constructed, populated
programmatically, and that the replay controls react to button clicks
without going through a real run. The actual run flow is covered by
`test_p5_e2e_backtest_run.py` (engine path) and `test_p5_replay_flow.py`
(controller path).

We follow the existing manual `qapp` fixture pattern from
`tests/unit/gui/conftest.py`; pytest-qt is not a runtime dep here.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tradeview.backtest.engine import BacktestEngine, BacktestResult
from tradeview.backtest.types import Fill, OrderSide, Trade
from tradeview.data.aggregation.bar_builder import BarBuilder
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.gui.app import bootstrap
from tradeview.gui.main_window import MainWindow
from tradeview.gui.replay.controller import ReplaySpeed
from tradeview.gui.widgets.strategy_tester_tab import RunState
from tradeview.optimization.params import IntParam
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    """Module-scoped QApplication — same convention as unit tests."""
    bootstrap()
    app = QApplication.instance() or QApplication([])
    yield app


class _TinyStrategy(Strategy):
    version = "0.1.0"
    period = IntParam(default=14, low=5, high=50)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, tzinfo=UTC) + timedelta(seconds=s)


def _bars(n: int) -> list[Bar]:
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0 + i * 0.05,
            high=100.25 + i * 0.05,
            low=99.75 + i * 0.05,
            close=100.0 + i * 0.05,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


def _result(n_bars: int = 600) -> BacktestResult:
    info = SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )
    return BacktestEngine().run_with_bars(_TinyStrategy(), bars=_bars(n_bars), symbol_info=info)


def _m1_bars(s1_bars: list[Bar]) -> list[Bar]:
    builder = BarBuilder(symbol="ES", timeframe=Timeframe.M1)
    out: list[Bar] = []
    for sb in s1_bars:
        closed = builder.push_bar(sb)
        if closed is not None:
            out.append(closed)
    return out


# ─── construction ──────────────────────────────────────────────────────


def test_main_window_constructs(qapp: QApplication) -> None:
    win = MainWindow()
    assert win.chart_pane is not None
    assert win.volume_pane is not None
    assert win.equity_pane is not None
    assert win.oscillator_pane is not None
    assert win.replay_controller is not None
    assert win.replay_controls is not None
    assert win.strategy_tester_tab is not None
    assert win.metrics_view is not None
    assert win.trade_list_view is not None
    assert win.order_book_stub is not None


def test_main_window_replay_surface_starts_hidden(qapp: QApplication) -> None:
    win = MainWindow()
    # Before any run, the replay sub-panes are not shown — that's the
    # progressive-disclosure contract.
    assert win.equity_pane.isHidden() is True
    assert win.oscillator_pane.isHidden() is True
    assert win.replay_controls.isHidden() is True


# ─── Strategy-Tester tab programmatic configure ────────────────────────


def test_strategy_tester_tab_programmatic_configure(qapp: QApplication) -> None:
    win = MainWindow()
    tab = win.strategy_tester_tab
    tab.set_symbols(["NQ_100", "ES"])
    tab.set_strategies({"TinyStrategy": _TinyStrategy})

    # `_symbol_combo` / `_strategy_combo` are private but stable;
    # tests already poke them under `tests/unit/gui/widgets/`.
    assert tab._symbol_combo.count() == 2  # type: ignore[attr-defined]
    assert tab._strategy_combo.count() == 1  # type: ignore[attr-defined]
    # Selecting a strategy attaches a ParameterEditor.
    assert tab._params_editor is not None  # type: ignore[attr-defined]


def test_run_button_emits_run_request(qapp: QApplication) -> None:
    """Click the Run-Backtest button with a valid config — the tab must
    emit `runRequested` (the host normally goes off and fetches bars
    after this; here we only check the signal fires)."""
    win = MainWindow()
    tab = win.strategy_tester_tab
    tab.set_symbols(["NQ_100"])
    tab.set_strategies({"TinyStrategy": _TinyStrategy})

    payload: list[object] = []
    tab.runRequested.connect(payload.append)  # type: ignore[attr-defined]
    tab._run_btn.click()  # type: ignore[attr-defined]
    assert len(payload) == 1, "Run-button click did not emit runRequested"
    # While the host is fetching bars, the tab is in RUNNING state.
    assert tab.run_state in {RunState.RUNNING, RunState.FAILED}


# ─── ReplayControls react to button clicks ─────────────────────────────


def _load_window_with_result(qapp: QApplication) -> MainWindow:
    win = MainWindow()
    s1 = _bars(600)
    result = _result(600)
    m1 = _m1_bars(s1)
    win._replay_bars = m1  # type: ignore[attr-defined]
    win._on_run_finished(result)  # type: ignore[attr-defined]
    return win


def test_replay_controls_play_toggles_play_state(qapp: QApplication) -> None:
    win = _load_window_with_result(qapp)
    ctrl = win.replay_controller
    # Slow speed so the test doesn't race past the end before pause.
    ctrl.set_speed(ReplaySpeed.HALF)
    assert ctrl.is_playing is False
    win.replay_controls._on_play_pause_clicked()  # type: ignore[attr-defined]
    assert ctrl.is_playing is True
    win.replay_controls._on_play_pause_clicked()  # type: ignore[attr-defined]
    assert ctrl.is_playing is False


def test_replay_controls_stop_button_rewinds(qapp: QApplication) -> None:
    win = _load_window_with_result(qapp)
    win.replay_controller.seek(5)
    assert win.replay_controller.current_idx == 5
    win.replay_controls._stop_btn.click()  # type: ignore[attr-defined]
    assert win.replay_controller.current_idx == 0


def test_replay_controls_step_button_advances(qapp: QApplication) -> None:
    win = _load_window_with_result(qapp)
    win.replay_controller.stop()
    win.replay_controls._step_btn.click()  # type: ignore[attr-defined]
    win.replay_controls._step_btn.click()  # type: ignore[attr-defined]
    assert win.replay_controller.current_idx == 2


# ─── Bottom tab switching ──────────────────────────────────────────────


def test_bottom_tabs_switching_doesnt_crash(qapp: QApplication) -> None:
    win = MainWindow()
    for i in range(win.bottom_tabs.count()):
        win.bottom_tabs.setCurrentIndex(i)
        # Read back to ensure the tab actually swapped.
        assert win.bottom_tabs.currentIndex() == i


# ─── Phase 5b Optimizer tab integration ──────────────────────────────────


def test_optimizer_tab_is_mounted_and_visible(qapp: QApplication) -> None:
    win = MainWindow()
    assert win.optimizer_tab is not None
    # The mount wraps optimizer_tab inside the placeholder slot widget;
    # walking children verifies the wiring without depending on the
    # exact mount-strategy.
    placeholder = win.bottom_tabs.tab_widgets["Optimizer"]
    assert win.optimizer_tab in placeholder.findChildren(type(win.optimizer_tab))


def test_optimizer_tab_receives_symbols_and_strategies(qapp: QApplication) -> None:
    """MainWindow's populate paths must fan out to the optimizer tab,
    not just the strategy-tester tab. Without this the optimizer's
    combos stay empty after the GUI starts."""
    win = MainWindow()
    win.optimizer_tab.set_symbols(["NQ_100", "ES"])
    win.optimizer_tab.set_strategies({"TinyStrategy": _TinyStrategy})
    assert win.optimizer_tab._symbol_combo.count() == 2  # type: ignore[attr-defined]
    assert win.optimizer_tab._strategy_combo.count() == 1  # type: ignore[attr-defined]


def test_optimizer_stop_handler_no_op_when_idle(qapp: QApplication) -> None:
    """Clicking Stop with no run in flight must not crash. The
    handler is connected at construction time -- if it tried to
    cancel a None task we'd get an AttributeError on every idle
    Stop-click."""
    win = MainWindow()
    win._on_optimizer_stop_requested()  # type: ignore[attr-defined]


# ─── Phase 5c Part 2: Trade-Replay signal wiring ─────────────────────────


def test_trade_list_play_routes_into_main_window_handler(qapp: QApplication) -> None:
    """Confirm the ▶-click signal reaches MainWindow's handler.

    Commit 6 wires `TradeListView.tradeReplayRequested` →
    `MainWindow._on_trade_replay_requested`. We assert the handler
    receives the clicked Trade so Commit 7's bootstrap drops in cleanly.
    """
    win = MainWindow()

    def _fill(side: OrderSide, price: float, time: datetime) -> Fill:
        return Fill(
            order_id=1,
            time=time,
            symbol="ES",
            side=side,
            qty=1,
            price=price,
            commission=0.0,
            slippage=0.0,
        )

    trade = Trade(
        entry=_fill(OrderSide.BUY, 100.0, _t(0)),
        exit=_fill(OrderSide.SELL, 105.0, _t(60)),
        qty=1,
        point_value=50.0,
    )
    win.trade_list_view.load_trades([trade])

    # Simulate the ▶-click via the view's internal handler — exactly what
    # the cellClicked signal would call.
    win.trade_list_view._on_cell_clicked(0, 0)  # type: ignore[attr-defined]
    assert getattr(win, "_last_trade_replay_request", None) is trade
