"""ReplayControls — transport / speed / timeline view over a ReplayController."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tickforge.backtest.engine import BacktestEngine, BacktestResult
from tickforge.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tickforge.gui.replay.controller import ReplayController, ReplaySpeed
from tickforge.gui.widgets.replay_controls import ReplayControls
from tickforge.strategy.base import Strategy
from tickforge.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _bars(n: int) -> list[Bar]:
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0,
            high=100.25,
            low=99.75,
            close=100.0,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


class _NoOp(Strategy):
    version = "0.1.0"

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        pass


def _result(n_bars: int = 50) -> BacktestResult:
    info = SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )
    return BacktestEngine().run_with_bars(_NoOp(), bars=_bars(n_bars), symbol_info=info)


def test_controls_initial_state(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    assert view._slider.maximum() == 0  # type: ignore[attr-defined]
    assert view._time_label.text() == "—"  # type: ignore[attr-defined]


def test_controls_load_updates_slider_range(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    ctrl.load(result=_result(40), bars=_bars(40))
    assert view._slider.maximum() == 39  # type: ignore[attr-defined]
    # Tick at 0 → label populated
    assert "1/40" in view._time_label.text()  # type: ignore[attr-defined]


def test_controls_seek_via_slider(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    ctrl.load(result=_result(40), bars=_bars(40))
    view._slider.setValue(20)  # type: ignore[attr-defined]
    assert ctrl.current_idx == 20


def test_controls_seek_does_not_echo_back_into_slider(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    ctrl.load(result=_result(40), bars=_bars(40))
    # Controller-driven seek must not toggle the suppression flag perma.
    ctrl.seek(10)
    assert view._slider.value() == 10  # type: ignore[attr-defined]
    view._slider.setValue(15)  # type: ignore[attr-defined]
    assert ctrl.current_idx == 15


def test_controls_speed_change_propagates(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    view._speed_combo.setCurrentText(ReplaySpeed.HUNDRED.label)  # type: ignore[attr-defined]
    assert ctrl.speed is ReplaySpeed.HUNDRED


def test_controls_play_pause_button_toggles(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    ctrl.load(result=_result(40), bars=_bars(40))
    view._on_play_pause_clicked()  # type: ignore[attr-defined]
    assert ctrl.is_playing is True
    view._on_play_pause_clicked()  # type: ignore[attr-defined]
    assert ctrl.is_playing is False


def test_controls_stop_button_resets_to_zero(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    ctrl.load(result=_result(40), bars=_bars(40))
    ctrl.seek(25)
    view._stop_btn.click()  # type: ignore[attr-defined]
    assert ctrl.current_idx == 0


def test_controls_step_button_advances_one_bar(qapp: object) -> None:
    ctrl = ReplayController()
    view = ReplayControls(ctrl)
    ctrl.load(result=_result(40), bars=_bars(40))
    view._step_btn.click()  # type: ignore[attr-defined]
    view._step_btn.click()  # type: ignore[attr-defined]
    assert ctrl.current_idx == 2


if __name__ == "__main__":
    pytest.main([__file__])
