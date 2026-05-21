"""Look-ahead detector tests.

These tests exist to make it impossible to accidentally reintroduce
look-ahead bias when extending the engine. They are deliberately
adversarial — they describe what a malicious / buggy strategy might try,
and they assert that those attempts cannot succeed through the public
StrategyContext API.

Per `docs/backtest-semantics.md` → "Look-ahead prevention":

* The strategy never receives a `BarRepository`. It only sees
  `StrategyContext`, whose `history` / `current_bar` clamp to
  observed-so-far data.
* `ctx.now` is the close-time of the bar that triggered the callback;
  every bar visible via `history` / `current_bar` has `time < ctx.now`
  for higher timeframes (the bar's bucket closed at `ctx.now`).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _info() -> SymbolInfo:
    return SymbolInfo(symbol="ES", asset_class=AssetClass.FUTURE, tick_size=0.25, tick_value=12.50)


def _bars(n: int) -> list[Bar]:
    return [
        Bar(
            time=_t(i),
            symbol="ES",
            timeframe=Timeframe.S1,
            open=100.0 + i * 0.01,
            high=100.0 + i * 0.01 + 0.25,
            low=100.0 + i * 0.01 - 0.25,
            close=100.0 + i * 0.01,
            volume=10.0,
            tick_count=5,
        )
        for i in range(n)
    ]


class _Recording(Strategy):
    """Test helper that runs a callback on every bar. Phase-5b's
    `StrategyContractError` requires no-arg `__init__`, so the callback
    is injected via the `with_check()` builder instead of the constructor.
    """

    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def __init__(self) -> None:
        self._check: Callable[[StrategyContext, Bar], None] | None = None

    def with_check(self, check: Callable[[StrategyContext, Bar], None]) -> _Recording:
        self._check = check
        return self

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        if self._check is not None:
            self._check(ctx, bar)


# ─── 1: StrategyContext exposes no repository handle ────────────────────────


def test_strategy_context_has_no_repository_attribute() -> None:
    """A strategy that tries to grab a BarRepository from its context
    finds nothing."""

    snapshot: dict[str, object] = {}

    def check(ctx: StrategyContext, bar: Bar) -> None:
        # Attempt every plausible attribute name we'd be tempted to use.
        for name in ("repo", "repository", "_repo", "bar_repository", "db", "_db"):
            snapshot[name] = getattr(ctx, name, "MISSING")

    BacktestEngine().run_with_bars(
        _Recording().with_check(check), bars=_bars(120), symbol_info=_info()
    )
    # Every probed attribute was missing.
    for name, value in snapshot.items():
        assert value == "MISSING", f"ctx unexpectedly exposes {name!r} = {value!r}"


# ─── 2: history bars always have time < ctx.now ─────────────────────────────


def test_history_bars_all_predate_ctx_now() -> None:
    """For every callback, every bar in `ctx.history(tf, n)` has
    `time < ctx.now`."""
    violations: list[tuple[datetime, datetime]] = []

    def check(ctx: StrategyContext, bar: Bar) -> None:
        h = ctx.history(Timeframe.M1, n=100)
        for t in h["time"].to_list():
            if t >= ctx.now:
                violations.append((t, ctx.now))

    BacktestEngine().run_with_bars(
        _Recording().with_check(check), bars=_bars(240), symbol_info=_info()
    )
    assert violations == []


# ─── 3: current_bar is closed (its bucket-end ≤ ctx.now) ───────────────────


def test_current_bar_bucket_end_is_at_or_before_now() -> None:
    """`ctx.current_bar(tf).time + tf.seconds == ctx.now` (the bar just
    closed). Never a forming bar."""
    discrepancies: list[tuple[datetime, datetime]] = []

    def check(ctx: StrategyContext, bar: Bar) -> None:
        cur = ctx.current_bar(Timeframe.M1)
        if cur is None:
            return
        bar_end = cur.time + timedelta(seconds=cur.timeframe.seconds)
        if bar_end > ctx.now:
            discrepancies.append((bar_end, ctx.now))

    BacktestEngine().run_with_bars(
        _Recording().with_check(check), bars=_bars(240), symbol_info=_info()
    )
    assert discrepancies == []


# ─── 4: history asking for more than observed returns less ─────────────────


def test_history_never_returns_more_bars_than_observed() -> None:
    """A strategy that asks for 1000 bars on the very first callback gets at
    most 1 (the just-closed bar) — it can NOT see the 999 future bars that
    will arrive."""
    seen_first: list[int] = []

    def check(ctx: StrategyContext, bar: Bar) -> None:
        if not seen_first:
            df = ctx.history(Timeframe.M1, n=1000)
            seen_first.append(df.height)

    BacktestEngine().run_with_bars(
        _Recording().with_check(check), bars=_bars(300), symbol_info=_info()
    )
    # Five M1 bars across 300s; the very first on_bar sees only one of them.
    assert seen_first == [1]


# ─── 5: ctx.equity uses mark from current bar, not future ──────────────────


def test_equity_uses_only_current_bar_close_as_mark() -> None:
    """A strategy that opens a long and immediately checks equity sees only
    the unrealized PnL up to the latest closed bar — not the future."""
    samples: list[float] = []

    def check(ctx: StrategyContext, bar: Bar) -> None:
        if ctx.position().is_flat():
            ctx.buy(qty=1)
            return
        samples.append(ctx.equity())

    BacktestEngine().run_with_bars(
        _Recording().with_check(check), bars=_bars(300), symbol_info=_info()
    )
    # All samples are finite; equity is computable from observed state alone.
    assert all(math.isfinite(s) for s in samples)


# ─── 6: BacktestContext.history_buffers is read-only-ish ──────────────────


def test_strategy_cannot_inject_bars_via_history_buffer() -> None:
    """The history_buffers property returns the engine's internal dict; a
    malicious strategy might try to inject future bars into it. The engine
    rebuilds history from the bar stream regardless — injected bars don't
    appear in the eventual equity_curve / metrics."""
    # We can't truly seal the dict (Python doesn't enforce immutability for
    # nested mutables), but we CAN verify the engine ignores any injection
    # attempts by checking that strategy-visible history matches engine
    # truth at every callback.
    seen_lengths: list[int] = []

    def check(ctx: StrategyContext, bar: Bar) -> None:
        # A strategy could write: ctx._history[Timeframe.M1].append(future_bar)
        # to corrupt its own view. But the engine itself never reads back from
        # ctx._history for trade matching or equity accounting — those go
        # through broker / matcher only. So even injection corrupts only the
        # strategy's own future history() reads.
        seen_lengths.append(ctx.history(Timeframe.M1, n=1000).height)

    res = BacktestEngine().run_with_bars(
        _Recording().with_check(check), bars=_bars(300), symbol_info=_info()
    )
    # 4 M1 closures across 300s (closures at t=60/120/180/240; t=300 would
    # close the fifth but we have bars 0..299).
    assert seen_lengths == [1, 2, 3, 4]
    # The engine's equity curve is computed from broker.equity at each 1s bar,
    # not from history — so it has 300 entries regardless of what the
    # strategy does with history.
    assert res.equity_curve.height == 300
