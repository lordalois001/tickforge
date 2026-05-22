"""TradeReplayController — per-trade replay state machine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from PySide6.QtCore import QEventLoop, QTimer

from tradeview.backtest.types import Fill, OrderSide, Trade
from tradeview.data.types import Bar, Timeframe
from tradeview.gui.replay.controller import ReplaySpeed
from tradeview.gui.replay.trade_replay_controller import (
    TradeReplayConfig,
    TradeReplayController,
)


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _make_s1_bars(n: int, *, base_price: float = 100.0) -> list[Bar]:
    out: list[Bar] = []
    for i in range(n):
        p = base_price + i * 0.1
        out.append(
            Bar(
                time=_t(i),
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
    return out


def _trade() -> Trade:
    entry = Fill(
        order_id=1,
        time=_t(0),
        symbol="ES",
        side=OrderSide.BUY,
        qty=1,
        price=100.0,
        commission=0.0,
        slippage=0.0,
    )
    exit_ = Fill(
        order_id=2,
        time=_t(120),
        symbol="ES",
        side=OrderSide.SELL,
        qty=1,
        price=105.0,
        commission=0.0,
        slippage=0.0,
    )
    return Trade(entry=entry, exit=exit_, qty=1, point_value=50.0)


def _config(
    *,
    n_bars: int = 180,
    sl_history: list[tuple[datetime, float]] | None = None,
    tp_history: list[tuple[datetime, float]] | None = None,
    higher_timeframe: Timeframe = Timeframe.M1,
) -> TradeReplayConfig:
    return TradeReplayConfig(
        trade=_trade(),
        s1_bars=_make_s1_bars(n_bars),
        higher_timeframe=higher_timeframe,
        sl_history=tuple(sl_history or []),
        tp_history=tuple(tp_history or []),
    )


def _spin(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


# ─── construction + config validation ─────────────────────────────────────


def test_config_rejects_s1_higher_timeframe() -> None:
    with pytest.raises(ValueError, match="higher_timeframe must be > S1"):
        TradeReplayConfig(
            trade=_trade(),
            s1_bars=_make_s1_bars(60),
            higher_timeframe=Timeframe.S1,
        )


def test_config_rejects_out_of_order_sl_history() -> None:
    with pytest.raises(ValueError, match="sorted ascending"):
        TradeReplayConfig(
            trade=_trade(),
            s1_bars=_make_s1_bars(60),
            higher_timeframe=Timeframe.M1,
            sl_history=((_t(60), 95.0), (_t(30), 96.0)),
        )


def test_config_rejects_out_of_order_tp_history() -> None:
    with pytest.raises(ValueError, match="sorted ascending"):
        TradeReplayConfig(
            trade=_trade(),
            s1_bars=_make_s1_bars(60),
            higher_timeframe=Timeframe.M1,
            tp_history=((_t(60), 110.0), (_t(30), 105.0)),
        )


# ─── load + initial state ─────────────────────────────────────────────────


def test_load_initialises_state_and_emits_loaded(qapp: object) -> None:
    c = TradeReplayController()
    loaded_calls: list[int] = []
    c.loaded.connect(loaded_calls.append)
    ticks: list[int] = []
    c.tickChanged.connect(ticks.append)

    cfg = _config(n_bars=120)
    c.load(cfg)

    assert loaded_calls == [120]
    assert c.current_idx == 0
    assert c.total_bars == 120
    assert c.is_playing is False
    # First push happened during load → there's a forming bar.
    assert c.forming_bar is not None
    # tickChanged(0) fired so widgets paint immediately.
    assert ticks == [0]


def test_load_empty_bars_emits_loaded_zero(qapp: object) -> None:
    c = TradeReplayController()
    loaded_calls: list[int] = []
    c.loaded.connect(loaded_calls.append)
    cfg = TradeReplayConfig(
        trade=_trade(),
        s1_bars=(),
        higher_timeframe=Timeframe.M1,
    )
    c.load(cfg)
    assert loaded_calls == [0]
    assert c.total_bars == 0
    assert c.forming_bar is None


# ─── step / seek + builder advancement ─────────────────────────────────────


def test_step_forward_pushes_one_bar_and_updates_forming(qapp: object) -> None:
    c = TradeReplayController()
    cfg = _config(n_bars=120)
    c.load(cfg)
    forming_at_0 = c.forming_bar
    assert forming_at_0 is not None

    c.step_forward()
    assert c.current_idx == 1
    forming_at_1 = c.forming_bar
    assert forming_at_1 is not None
    # close advanced to s1_bars[1].close
    assert forming_at_1.close == cfg.s1_bars[1].close


def test_step_forward_closes_higher_tf_bar_at_boundary(qapp: object) -> None:
    """At idx=60 (= one M1 worth of 1s bars), the M1 builder closes a
    bar; controller stashes it in `closed_higher_tf_bars`."""
    c = TradeReplayController()
    c.load(_config(n_bars=120))
    # 0 closed yet
    assert c.closed_higher_tf_bars == []
    # Step to just past the 60s mark.
    for _ in range(60):
        c.step_forward()
    # One M1 closed.
    assert len(c.closed_higher_tf_bars) == 1
    assert c.closed_higher_tf_bars[0].timeframe is Timeframe.M1


def test_seek_forward_advances_in_one_pass(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=120))
    c.seek(60)
    assert c.current_idx == 60
    # Forming bar after seek = a brand-new M1 bucket opened at s=60.
    assert c.forming_bar is not None
    assert c.forming_bar.close == c._config.s1_bars[60].close  # type: ignore[attr-defined,union-attr]


def test_seek_backward_rebuilds_state(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=180))
    c.seek(120)
    assert len(c.closed_higher_tf_bars) == 2  # M1 closes at s=60, 120

    c.seek(30)
    # Backward seek must reset; only forming bar exists.
    assert c.current_idx == 30
    assert c.closed_higher_tf_bars == []
    assert c.forming_bar is not None


def test_seek_clamps_to_range(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=60))
    c.seek(999)
    assert c.current_idx == 59  # clamped to total_bars - 1
    c.seek(-5)
    assert c.current_idx == 0


# ─── SL / TP level history ──────────────────────────────────────────────────


def test_sl_initial_value_emits_on_load(qapp: object) -> None:
    c = TradeReplayController()
    sl_signals: list[tuple[float, datetime]] = []
    c.slLevelChanged.connect(lambda price, time: sl_signals.append((price, time)))
    c.load(_config(n_bars=60, sl_history=[(_t(0), 95.0)]))
    assert sl_signals == [(95.0, _t(0))]
    assert c.current_sl == (95.0, _t(0))


def test_sl_history_advances_with_playhead(qapp: object) -> None:
    c = TradeReplayController()
    sl_signals: list[tuple[float, datetime]] = []
    c.slLevelChanged.connect(lambda price, time: sl_signals.append((price, time)))
    c.load(
        _config(
            n_bars=180,
            sl_history=[(_t(0), 95.0), (_t(60), 96.5), (_t(120), 97.5)],
        )
    )
    # at idx=0 only the initial is active
    assert sl_signals == [(95.0, _t(0))]
    c.seek(60)
    assert sl_signals[-1] == (96.5, _t(60))
    c.seek(120)
    assert sl_signals[-1] == (97.5, _t(120))
    # Seeking past the last history entry doesn't fire again.
    n_before = len(sl_signals)
    c.seek(150)
    assert len(sl_signals) == n_before


def test_tp_history_independent_of_sl(qapp: object) -> None:
    c = TradeReplayController()
    tp_signals: list[tuple[float, datetime]] = []
    c.tpLevelChanged.connect(lambda price, time: tp_signals.append((price, time)))
    c.load(
        _config(
            n_bars=120,
            sl_history=[(_t(0), 95.0)],
            tp_history=[(_t(0), 105.0), (_t(60), 108.0)],
        )
    )
    assert tp_signals == [(105.0, _t(0))]
    c.seek(60)
    assert tp_signals[-1] == (108.0, _t(60))


def test_sl_history_with_future_first_entry_emits_nothing_at_load(qapp: object) -> None:
    c = TradeReplayController()
    sl_signals: list[tuple[float, datetime]] = []
    c.slLevelChanged.connect(lambda price, time: sl_signals.append((price, time)))
    c.load(_config(n_bars=120, sl_history=[(_t(30), 95.0)]))
    # First history entry's time is 30 > current 0 → nothing active yet.
    assert sl_signals == []
    c.seek(30)
    assert sl_signals == [(95.0, _t(30))]


# ─── ms-per-tick override ──────────────────────────────────────────────────


def test_ms_per_tick_overrides_enum_pacing(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config())
    # Default speed = ONE = 1000ms / 1 bar.
    assert c.ms_per_tick is None
    c.set_ms_per_tick(250)
    assert c.ms_per_tick == 250
    # `_bars_per_tick` collapses to 1 in stepless mode regardless of enum.
    c.set_speed(ReplaySpeed.HUNDRED)  # enum bars_per_tick=16
    # set_speed resets ms override.
    assert c.ms_per_tick is None


def test_ms_per_tick_clamps_to_range(qapp: object) -> None:
    c = TradeReplayController()
    c.set_ms_per_tick(1)  # below 16
    assert c.ms_per_tick == 16
    c.set_ms_per_tick(10_000)  # above 5000
    assert c.ms_per_tick == 5000


# ─── play / pause / stop ───────────────────────────────────────────────────


def test_play_advances_via_timer(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=120))
    c.set_speed(ReplaySpeed.TEN)
    c.play()
    assert c.is_playing is True
    _spin(150)  # well over the 100ms interval
    assert c.current_idx > 0
    c.pause()
    assert c.is_playing is False


def test_stop_rewinds_to_zero(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=120))
    c.seek(60)
    assert c.current_idx == 60
    c.stop()
    assert c.current_idx == 0
    assert c.closed_higher_tf_bars == []  # rebuild state


def test_play_at_end_restarts_from_zero(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=60))
    c.seek(59)  # at end
    c.play()
    # Re-load triggers a full rewind to 0.
    assert c.current_idx == 0
    assert c.is_playing is True
    c.pause()


def test_replay_finished_fires_at_end(qapp: object) -> None:
    c = TradeReplayController()
    c.load(_config(n_bars=10))
    finished: list[None] = []
    c.replayFinished.connect(lambda: finished.append(None))
    c.set_speed(ReplaySpeed.MAX)
    c.play()
    _spin(200)
    assert finished, "replayFinished should fire once playback reaches the end"


# ─── Hypothesis: forming-bar look-ahead ────────────────────────────────────


@settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(
    seed_price=st.floats(min_value=50.0, max_value=500.0),
    n_bars=st.integers(min_value=10, max_value=150),
)
def test_forming_bar_close_never_exceeds_running_max_of_1s_closes(
    qapp: object, seed_price: float, n_bars: int
) -> None:
    """Look-ahead invariant: at any playhead position, the forming bar's
    close is bounded above by the max of 1s closes seen so far."""
    s1_bars = _make_s1_bars(n_bars, base_price=seed_price)
    cfg = TradeReplayConfig(
        trade=_trade(),
        s1_bars=s1_bars,
        higher_timeframe=Timeframe.M1,
    )
    c = TradeReplayController()
    c.load(cfg)

    running_max = s1_bars[0].close
    for i in range(n_bars):
        if i > 0:
            c.step_forward()
        running_max = max(running_max, s1_bars[i].close)
        if c.forming_bar is not None:
            assert c.forming_bar.close <= running_max + 1e-9, (
                f"forming.close={c.forming_bar.close} > running max "
                f"s1.close={running_max} at idx={i}"
            )
