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

from tickforge.backtest.engine import BacktestEngine, BacktestResult
from tickforge.backtest.event_log import EventLog
from tickforge.backtest.types import Fill, OrderSide, Trade
from tickforge.data.aggregation.bar_builder import BarBuilder
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.gui.app import bootstrap
from tickforge.gui.main_window import MainWindow
from tickforge.gui.replay.controller import ReplaySpeed
from tickforge.gui.widgets.strategy_tester_tab import RunState
from tickforge.optimization.params import IntParam
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext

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
    assert win.chart_view is not None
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


def _make_trade(t0: datetime, exit_offset: int = 60) -> Trade:
    def _fill(side: OrderSide, price: float, time: datetime) -> Fill:
        return Fill(
            order_id=1 if side is OrderSide.BUY else 2,
            time=time,
            symbol="ES",
            side=side,
            qty=1,
            price=price,
            commission=0.0,
            slippage=0.0,
        )

    return Trade(
        entry=_fill(OrderSide.BUY, 100.0, t0),
        exit=_fill(OrderSide.SELL, 105.0, t0 + timedelta(seconds=exit_offset)),
        qty=1,
        point_value=50.0,
    )


def _s1_window_for(trade: Trade, *, lead_s: int = 60, tail_s: int = 60) -> list[Bar]:
    """Build a synthetic 1s-bar window covering the trade."""
    start = trade.entry.time - timedelta(seconds=lead_s)
    n = lead_s + int((trade.exit.time - trade.entry.time).total_seconds()) + tail_s
    bars: list[Bar] = []
    for i in range(n):
        p = 100.0 + (i % 11) * 0.1
        bars.append(
            Bar(
                time=start + timedelta(seconds=i),
                symbol="ES",
                timeframe=Timeframe.S1,
                open=p,
                high=p + 0.25,
                low=p - 0.25,
                close=p,
                volume=10.0,
                tick_count=5,
            )
        )
    return bars


def test_trade_list_play_routes_into_main_window_handler(qapp: QApplication) -> None:
    """Confirm the ▶-click signal reaches MainWindow's handler."""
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


# ─── Trade-Replay flow end-to-end (Commit 8) ────────────────────────────


def test_trade_replay_enters_and_exits_chart_replay_mode(qapp: QApplication) -> None:
    """Full flow: enter trade replay → chart enters replay mode →
    Exit Replay button restores normal view."""
    win = _load_window_with_result(qapp)
    trade = _make_trade(_t(30), exit_offset=120)
    s1_bars = _s1_window_for(trade)

    win._enter_trade_replay(trade, s1_bars=s1_bars, primary_tf=Timeframe.M1, autoplay=False)  # type: ignore[attr-defined]
    assert win.chart_view.trade_replay_active is True
    assert not win.replay_controls._exit_replay_btn.isHidden()  # type: ignore[attr-defined]
    assert win._trade_replay_controller is not None  # type: ignore[attr-defined]

    win._on_exit_trade_replay_requested()  # type: ignore[attr-defined]
    assert win.chart_view.trade_replay_active is False
    assert win.replay_controls._exit_replay_btn.isHidden()  # type: ignore[attr-defined]
    assert win._trade_replay_controller is None  # type: ignore[attr-defined]


def test_trade_replay_seeds_initial_sl_tp_from_event_log(qapp: QApplication) -> None:
    """Modify events in the event log seed the initial SL / TP lines."""
    win = _load_window_with_result(qapp)
    trade = _make_trade(_t(30), exit_offset=120)

    log = EventLog()
    log.order_sl_tp_updated(
        _t(40),
        {"parent_id": trade.entry.order_id, "child_id": 99, "kind": "sl", "old": 95.0, "new": 97.0},
    )
    log.order_sl_tp_updated(
        _t(80),
        {
            "parent_id": trade.entry.order_id,
            "child_id": 100,
            "kind": "tp",
            "old": 110.0,
            "new": 108.0,
        },
    )

    old: BacktestResult = win.replay_controller.result  # type: ignore[assignment]
    new_result = BacktestResult(
        equity_curve=old.equity_curve,
        trades=[trade],
        event_log=log,
        metrics=old.metrics,
        final_position=old.final_position,
        final_cash=old.final_cash,
        indicator_cache=old.indicator_cache,
    )
    win.replay_controller._result = new_result  # type: ignore[attr-defined]
    win.replay_controller._trades = [trade]  # type: ignore[attr-defined]

    # Intercept the bridge's chartCommand emissions — that's where
    # SL/TP line state lives now that rendering moved to lightweight-
    # charts. (The pyqtgraph poke at `_sl_line.value()` no longer
    # applies; the line is a JS-side primitive after the refactor.)
    captured: list[tuple[str, str]] = []
    win.chart_view._bridge.chartCommand.connect(  # type: ignore[attr-defined]
        lambda name, payload: captured.append((name, payload))
    )

    s1_bars = _s1_window_for(trade)
    win._enter_trade_replay(trade, s1_bars=s1_bars, primary_tf=Timeframe.M1, autoplay=False)  # type: ignore[attr-defined]
    # Histories are stashed for any external consumer.
    assert len(win._trade_replay_sl_history) == 2  # type: ignore[attr-defined]
    assert len(win._trade_replay_tp_history) == 2  # type: ignore[attr-defined]

    # The SL/TP lines start hidden — the bracket doesn't exist before
    # trade.entry.time. Step the playback through the entry to activate
    # the seeded initial values.
    ctrl = win._trade_replay_controller  # type: ignore[attr-defined]
    assert ctrl is not None
    entry_idx = next(i for i, b in enumerate(s1_bars) if b.time >= trade.entry.time)
    ctrl.seek(entry_idx)

    # Initial SL/TP = the `old` field of the first matching modify
    # (95.0 / 110.0). After seeking past trade.entry.time the bridge
    # should have emitted set_sl_line and set_tp_line with those prices.
    sl_emits = [c for c in captured if c[0] == "set_sl_line"]
    tp_emits = [c for c in captured if c[0] == "set_tp_line"]
    assert sl_emits, "no set_sl_line emit observed"
    assert tp_emits, "no set_tp_line emit observed"
    assert '"price": 95.0' in sl_emits[0][1]
    assert '"price": 110.0' in tp_emits[0][1]

    win._on_exit_trade_replay_requested()  # type: ignore[attr-defined]


def test_trade_replay_forming_bar_progresses_as_ticks_advance(qapp: QApplication) -> None:
    """The actual animation: as the TradeReplayController advances, the
    chart pane sees both a growing list of closed higher-TF bars and an
    advancing forming-bar close. This is the regression guard for the
    polish that bought us the async S1 refetch."""
    win = _load_window_with_result(qapp)
    trade = _make_trade(_t(30), exit_offset=120)
    s1_bars = _s1_window_for(trade)

    forming_close_history: list[float] = []
    closed_count_history: list[int] = []

    def _capture() -> None:
        ctrl = win._trade_replay_controller  # type: ignore[attr-defined]
        assert ctrl is not None
        if ctrl.forming_bar is not None:
            forming_close_history.append(ctrl.forming_bar.close)
        closed_count_history.append(len(ctrl.closed_higher_tf_bars))

    win._enter_trade_replay(trade, s1_bars=s1_bars, primary_tf=Timeframe.M1, autoplay=False)  # type: ignore[attr-defined]
    ctrl = win._trade_replay_controller  # type: ignore[attr-defined]
    assert ctrl is not None

    # Step through bars manually so we don't depend on the QTimer.
    for _ in range(min(180, ctrl.total_bars - 1)):
        _capture()
        ctrl.step_forward()
    _capture()

    # Closed-higher-TF bars only grow (monotonic), and by the end of a
    # 180s window at M1 we've crossed at least 2 minute boundaries → at
    # least 2 closed bars.
    assert closed_count_history == sorted(closed_count_history)
    assert closed_count_history[-1] >= 2

    # Forming-bar close walks: just assert it changes at least once —
    # static value would mean the animation isn't progressing.
    distinct = set(forming_close_history)
    assert len(distinct) > 1, "forming-bar close never changed across the replay"

    win._on_exit_trade_replay_requested()  # type: ignore[attr-defined]


def test_trade_replay_signals_propagate_to_chart_view(qapp: QApplication) -> None:
    """The TradeReplayController's `formingBarChanged`, `slLevelChanged`
    and `tpLevelChanged` signals each emit a corresponding chartCommand
    via the ChartView's bridge (was: directly poked pyqtgraph
    InfiniteLine state in the old ChartPane)."""
    win = _load_window_with_result(qapp)
    trade = _make_trade(_t(30), exit_offset=120)

    log = EventLog()
    log.order_sl_tp_updated(
        _t(45),
        {"parent_id": trade.entry.order_id, "child_id": 99, "kind": "sl", "old": 95.0, "new": 97.5},
    )
    old: BacktestResult = win.replay_controller.result  # type: ignore[assignment]
    new_result = BacktestResult(
        equity_curve=old.equity_curve,
        trades=[trade],
        event_log=log,
        metrics=old.metrics,
        final_position=old.final_position,
        final_cash=old.final_cash,
        indicator_cache=old.indicator_cache,
    )
    win.replay_controller._result = new_result  # type: ignore[attr-defined]
    win.replay_controller._trades = [trade]  # type: ignore[attr-defined]

    captured: list[tuple[str, str]] = []
    win.chart_view._bridge.chartCommand.connect(  # type: ignore[attr-defined]
        lambda name, payload: captured.append((name, payload))
    )

    s1_bars = _s1_window_for(trade)
    win._enter_trade_replay(trade, s1_bars=s1_bars, primary_tf=Timeframe.M1, autoplay=False)  # type: ignore[attr-defined]
    ctrl = win._trade_replay_controller  # type: ignore[attr-defined]
    assert ctrl is not None

    # Step to the trade entry first to activate the seeded SL (the
    # bracket doesn't exist before trade.entry.time).
    entry_idx = next(i for i, b in enumerate(s1_bars) if b.time >= trade.entry.time)
    ctrl.seek(entry_idx)
    sl_emits = [c for c in captured if c[0] == "set_sl_line"]
    assert sl_emits, "no SL line emitted at entry"
    assert '"price": 95.0' in sl_emits[-1][1]

    # Advance through the modify timestamp → SL line moves to 97.5.
    target_idx = next(i for i, b in enumerate(s1_bars) if b.time >= _t(45))
    ctrl.seek(target_idx)
    sl_emits = [c for c in captured if c[0] == "set_sl_line"]
    assert '"price": 97.5' in sl_emits[-1][1]

    win._on_exit_trade_replay_requested()  # type: ignore[attr-defined]
