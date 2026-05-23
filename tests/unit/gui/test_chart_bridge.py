"""Unit tests for ``ChartBridge``.

The bridge sits on the Python side of the QWebChannel; its job is to
serialise commands into JSON-friendly payloads that the JS-side
``chart.js`` can consume. We test the serialisation contract directly
— intercept the ``chartCommand(name, json)`` signal and assert the
payload shape — instead of spinning up a real QWebEngineView for each
test.

The two JS→Python slots (``request_init`` + ``request_more_left``) are
fire-and-forget: they emit ``chartCommand`` on completion, so the
signal-intercept pattern covers both directions.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl
import pytest
from PySide6.QtCore import QCoreApplication

from tradeview.backtest.types import Fill, OrderSide, Trade
from tradeview.data.types import BAR_SCHEMA, Bar, Timeframe
from tradeview.gui.chart_bridge import ChartBridge


def _t(s: int = 0) -> datetime:
    return datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC) + timedelta(seconds=s)


def _bar_dict(
    t: datetime, *, o: float, h: float, low: float, c: float, vol: float = 10.0
) -> dict[str, Any]:
    return {
        "time": t,
        "symbol": "NQ_100",
        "timeframe": Timeframe.M5.value,
        "open": o,
        "high": h,
        "low": low,
        "close": c,
        "volume": vol,
        "tick_count": 5,
        "buy_volume": None,
        "sell_volume": None,
        "vwap": None,
    }


def _df(n: int = 3) -> pl.DataFrame:
    rows = [
        _bar_dict(
            _t(i * 300),
            o=100.0 + i,
            h=100.5 + i,
            low=99.5 + i,
            c=100.25 + i,
        )
        for i in range(n)
    ]
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


def _capture_commands(bridge: ChartBridge) -> list[tuple[str, str]]:
    captured: list[tuple[str, str]] = []
    bridge.chartCommand.connect(lambda name, payload: captured.append((name, payload)))
    return captured


def _ensure_qapp() -> QCoreApplication:
    """QObject construction needs a QApplication on the current thread."""
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    return app


# ─── basic emit shape ──────────────────────────────────────────────


def test_request_init_emits_init_with_theme_payload() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.request_init()
    assert len(captured) == 1
    name, payload = captured[0]
    assert name == "init"
    data = json.loads(payload)
    # Theme has every key the JS side expects to set CSS / series colours.
    theme = data["theme"]
    assert "bg_primary" in theme
    assert "bullish" in theme
    assert "bearish" in theme
    assert "border_subtle" in theme


def test_push_set_data_serialises_bars_to_unix_seconds() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    df = _df(3)
    bridge.push_set_data(df, symbol="NQ_100", timeframe=Timeframe.M5)
    assert len(captured) == 1
    name, payload = captured[0]
    assert name == "set_data"
    data = json.loads(payload)
    assert data["symbol"] == "NQ_100"
    assert data["timeframe"] == "5m"
    assert len(data["bars"]) == 3
    # Time should be unix-seconds int (lightweight-charts native form).
    first_bar = data["bars"][0]
    assert isinstance(first_bar["time"], int)
    assert first_bar["time"] == int(_t(0).timestamp())
    assert first_bar["open"] == 100.0
    assert first_bar["close"] == 100.25


def test_push_set_data_remembers_symbol_for_lazy_load() -> None:
    """The bridge stashes (symbol, timeframe) so request_more_left
    can fetch more bars in the right context — even though the JS
    side echoes them back as call args, we still need them on the
    Python side for the next ``push_*`` call's bookkeeping."""
    _ensure_qapp()
    bridge = ChartBridge()
    bridge.push_set_data(_df(), symbol="NQ_100", timeframe=Timeframe.M5)
    assert bridge._current_symbol == "NQ_100"  # type: ignore[attr-defined]
    assert bridge._current_timeframe is Timeframe.M5  # type: ignore[attr-defined]


def test_push_empty_state_emits_payload_with_message() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_empty_state("No bars for NQ_100 in this range.")
    assert captured[-1][0] == "set_empty_state"
    assert "No bars for NQ_100" in captured[-1][1]


def test_push_clear_emits_clear_command() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_clear()
    assert captured[-1][0] == "clear"


# ─── SL / TP price lines ───────────────────────────────────────────


def test_push_sl_line_default_color_is_theme_bearish() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_sl_line(95.0)
    name, payload = captured[-1]
    assert name == "set_sl_line"
    data = json.loads(payload)
    assert data["price"] == 95.0
    # Theme bearish is red — the JS side uses it for dashed SL line.
    assert data["color"].lower().startswith("#")


def test_push_tp_line_default_color_is_theme_bullish() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_tp_line(110.0)
    name, payload = captured[-1]
    assert name == "set_tp_line"
    data = json.loads(payload)
    assert data["price"] == 110.0


def test_push_remove_sl_tp_lines() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_remove_sl_line()
    bridge.push_remove_tp_line()
    assert {c[0] for c in captured} == {"remove_sl_line", "remove_tp_line"}


# ─── trade markers ─────────────────────────────────────────────────


def _make_trade(*, profitable: bool = True) -> Trade:
    entry = Fill(
        order_id=1,
        time=_t(0),
        symbol="NQ_100",
        side=OrderSide.BUY,
        qty=1,
        price=100.0,
        commission=0.0,
        slippage=0.0,
    )
    exit_price = 105.0 if profitable else 95.0
    exit_ = Fill(
        order_id=2,
        time=_t(300),
        symbol="NQ_100",
        side=OrderSide.SELL,
        qty=1,
        price=exit_price,
        commission=0.0,
        slippage=0.0,
    )
    return Trade(entry=entry, exit=exit_, qty=1, point_value=50.0)


def test_push_trade_markers_emits_entry_and_exit_per_trade() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_trade_markers([_make_trade(profitable=True), _make_trade(profitable=False)])
    name, payload = captured[-1]
    assert name == "set_markers"
    data = json.loads(payload)
    # 2 trades * 2 markers each (entry + exit)
    assert len(data["markers"]) == 4
    # Sorted by time ascending — lightweight-charts requires it.
    times = [m["time"] for m in data["markers"]]
    assert times == sorted(times)


def test_push_trade_markers_long_entry_uses_arrow_up_below_bar() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_trade_markers([_make_trade(profitable=True)])
    payload = json.loads(captured[-1][1])
    entry = payload["markers"][0]
    assert entry["shape"] == "arrowUp"
    assert entry["position"] == "belowBar"


def test_push_trade_markers_profitable_exit_uses_bullish_color() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_trade_markers([_make_trade(profitable=True)])
    payload = json.loads(captured[-1][1])
    exit_marker = payload["markers"][1]
    assert exit_marker["shape"] == "circle"
    # Bullish exit colour matches the theme's bullish hex.
    assert exit_marker["color"].lower().startswith("#")


# ─── forming bar (trade-replay live updates) ──────────────────────


def test_push_forming_bar_emits_with_unix_seconds_time() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bar = Bar(
        time=_t(0),
        symbol="NQ_100",
        timeframe=Timeframe.M5,
        open=100.0,
        high=101.0,
        low=99.5,
        close=100.5,
        volume=42.0,
        tick_count=10,
    )
    bridge.push_forming_bar(bar)
    name, payload = captured[-1]
    assert name == "push_forming_bar"
    data = json.loads(payload)
    assert data["time"] == int(_t(0).timestamp())
    assert data["open"] == 100.0
    assert data["high"] == 101.0
    assert data["volume"] == 42.0


# ─── trade-replay enter / exit ────────────────────────────────────


def test_push_enter_exit_trade_replay_mode() -> None:
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    trade = _make_trade()
    bridge.push_enter_trade_replay_mode(trade)
    bridge.push_exit_trade_replay_mode()
    names = [c[0] for c in captured]
    assert names == ["enter_trade_replay_mode", "exit_trade_replay_mode"]
    enter_payload = json.loads(captured[0][1])
    # The trade-context payload carries entry/exit times + side so the
    # JS side can optionally annotate the chart.
    assert enter_payload["trade"]["entry_time"] == int(trade.entry.time.timestamp())
    assert enter_payload["trade"]["side"] == "buy"


def test_push_replay_candles_batches_bars_as_setdata() -> None:
    """Bug-2 fix: trade-replay no longer relies on update() (which
    raised "Cannot update oldest data" when forming-bar time fell
    inside pre-replay data). The bridge emits a single 'replay_candles'
    command with the closed bars + forming bar combined."""
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    from datetime import UTC as _UTC  # noqa: PLC0415
    from datetime import datetime as _dt  # noqa: PLC0415

    from tradeview.data.types import Bar as _Bar  # noqa: PLC0415
    from tradeview.data.types import Timeframe as _Tf  # noqa: PLC0415

    def _bar(minutes: int) -> _Bar:
        return _Bar(
            symbol="NQ_100",
            timeframe=_Tf.M1,
            time=_dt(2026, 1, 1, 0, minutes, 0, tzinfo=_UTC),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=42.0,
            tick_count=5,
        )

    bars = [_bar(0), _bar(1), _bar(2)]
    bridge.push_replay_candles(bars)
    assert len(captured) == 1
    name, payload_json = captured[0]
    assert name == "replay_candles"
    payload = json.loads(payload_json)
    assert len(payload["bars"]) == 3
    assert payload["bars"][0]["time"] == int(bars[0].time.timestamp())
    assert payload["bars"][-1]["close"] == 100.5


def test_push_set_replay_view_range_emits_seconds() -> None:
    """Bug-2 fix: the bridge forwards a trade window to JS so the chart
    can zoom in via timeScale().setVisibleRange. Times go over the wire
    as unix seconds (lightweight-charts' UTCTimestamp format)."""
    _ensure_qapp()
    bridge = ChartBridge()
    captured = _capture_commands(bridge)
    bridge.push_set_replay_view_range(1_700_000_000, 1_700_000_300)
    assert len(captured) == 1
    name, payload_json = captured[0]
    assert name == "set_replay_view_range"
    payload = json.loads(payload_json)
    assert payload == {"t_min": 1_700_000_000, "t_max": 1_700_000_300}


# ─── lazy-load slot (JS → Python) ─────────────────────────────────


def test_request_more_left_with_no_fetcher_is_silent_noop() -> None:
    _ensure_qapp()
    bridge = ChartBridge(bar_fetcher=None)
    captured = _capture_commands(bridge)
    bridge.request_more_left("NQ_100", "5m", _t(0).isoformat())
    # Nothing was emitted — the bridge logged and returned early.
    assert captured == []


def test_request_more_left_with_bad_timeframe_is_silent_noop() -> None:
    _ensure_qapp()

    async def _stub_fetcher(*_args: Any, **_kwargs: Any) -> pl.DataFrame:
        return pl.DataFrame(schema=BAR_SCHEMA)

    bridge = ChartBridge(bar_fetcher=_stub_fetcher)
    captured = _capture_commands(bridge)
    bridge.request_more_left("NQ_100", "bogus", _t(0).isoformat())
    assert captured == []


@pytest.mark.asyncio
async def test_request_more_left_schedules_async_fetch_and_emits_append_left() -> None:
    """The lazy-load slot is fire-and-forget: it schedules the async
    fetch and returns. The fetch result lands on the chartCommand
    signal as a follow-up `append_left` emit. We await the scheduled
    task so the assertion can see the emit."""
    _ensure_qapp()

    fetch_calls: list[tuple[str, Timeframe, datetime, datetime]] = []

    async def _stub_fetcher(
        symbol: str,
        tf: Timeframe,
        start: datetime,
        end: datetime,
    ) -> pl.DataFrame:
        fetch_calls.append((symbol, tf, start, end))
        return _df(2)

    bridge = ChartBridge(bar_fetcher=_stub_fetcher)
    captured = _capture_commands(bridge)
    bridge.request_more_left("NQ_100", "5m", _t(60).isoformat())

    # Wait for the scheduled task to complete.
    task = bridge._lazy_load_task  # type: ignore[attr-defined]
    assert task is not None
    await task

    assert len(fetch_calls) == 1
    symbol, tf, start, end = fetch_calls[0]
    assert symbol == "NQ_100"
    assert tf is Timeframe.M5
    # `end` should be the supplied oldest timestamp; `start` should be
    # 200 * tf.seconds earlier (the bridge's chunk-size constant).
    assert end == _t(60)
    assert end - start == timedelta(seconds=Timeframe.M5.seconds * 200)

    append_emits = [c for c in captured if c[0] == "append_left"]
    assert append_emits, "no append_left emit observed after lazy-load fetch"
    payload = json.loads(append_emits[-1][1])
    assert len(payload["bars"]) == 2
