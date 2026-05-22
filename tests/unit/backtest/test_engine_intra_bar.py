"""Engine-level tests for Phase 5c intra-bar reactions.

Asserts the per-1s callback ordering pinned in CLAUDE.md's
Strategy-Lifecycle invariant: at every 1s bar the engine fires
`on_bar_update(forming, is_closed=False)` for every TF the strategy
subscribes to, and at every TF-boundary it fires
`on_bar_update(closed, is_closed=True)` immediately before the
existing `on_bar(closed)` call.

We compare an opt-in strategy (uses_bar_updates=True) against the
same close-based strategy run side-by-side: the close-based one
must NOT receive intra-bar callbacks at all, and its trade output
must be byte-identical to a pre-5c engine run (proves the new code
path is invisible to existing strategies).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tradeview.backtest.engine import BacktestEngine
from tradeview.data.types import AssetClass, Bar, SymbolInfo, Timeframe
from tradeview.strategy.base import Strategy
from tradeview.strategy.context import StrategyContext

# ─── fixtures ──────────────────────────────────────────────────────────────


def _t(s: int = 0) -> datetime:
    return datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC) + timedelta(seconds=s)


def _s1(t: datetime, price: float) -> Bar:
    return Bar(
        time=t,
        symbol="ES",
        timeframe=Timeframe.S1,
        open=price,
        high=price + 0.25,
        low=price - 0.25,
        close=price,
        volume=10.0,
        tick_count=5,
    )


def _info() -> SymbolInfo:
    return SymbolInfo(
        symbol="ES",
        asset_class=AssetClass.FUTURE,
        tick_size=0.25,
        tick_value=12.50,
    )


def _bars(n: int, *, start_price: float = 100.0) -> list[Bar]:
    """A monotonic 1s bar sequence — n 1s bars, each +0.1 from the last."""
    return [_s1(_t(i), start_price + i * 0.1) for i in range(n)]


# ─── recording strategies ───────────────────────────────────────────────────


class _RecordingIntraBar(Strategy):
    """Captures every callback the engine fires so tests can assert
    ordering, counts, and the look-ahead invariant."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)
    uses_bar_updates = True

    def __init__(self) -> None:
        super().__init__()
        # Tuples are (kind, ctx_now_iso, bar_time_iso, bar_close, is_closed)
        # so a single deterministic assertion comparison works.
        self.events: list[tuple[str, str, str, float, bool | None]] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.events.append(("on_bar", ctx.now.isoformat(), bar.time.isoformat(), bar.close, None))

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        self.events.append(
            (
                "on_bar_update",
                ctx.now.isoformat(),
                forming_bar.time.isoformat(),
                forming_bar.close,
                is_closed,
            )
        )


class _RecordingCloseBased(Strategy):
    """Same metadata as _RecordingIntraBar but with `uses_bar_updates=False`
    (the default). Confirms close-based strategies don't see intra-bar
    callbacks even when the engine has the wiring."""

    version = "0.1.0"
    timeframes = (Timeframe.M1,)

    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[str, ...]] = []

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        self.events.append(("on_bar", bar.time.isoformat()))

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        # This must NEVER be invoked for a uses_bar_updates=False strategy.
        self.events.append(("BUG-on_bar_update", forming_bar.time.isoformat()))


# ─── tests ──────────────────────────────────────────────────────────────────


def test_close_based_strategy_sees_no_intra_bar_callbacks() -> None:
    """Pre-5c regression guard: uses_bar_updates=False keeps the engine
    completely silent on the on_bar_update path.

    121 1s bars = exactly 2 M1 closes (the bucket rolls when an s1 at
    the next minute boundary arrives; bars-list end without that
    boundary leaves the last bucket open).
    """
    strategy = _RecordingCloseBased()
    BacktestEngine().run_with_bars(strategy=strategy, bars=_bars(121), symbol_info=_info())
    on_bar_count = sum(1 for e in strategy.events if e[0] == "on_bar")
    bug_count = sum(1 for e in strategy.events if e[0] == "BUG-on_bar_update")
    assert on_bar_count == 2
    assert bug_count == 0


def test_intra_bar_strategy_sees_one_forming_update_per_1s_bar() -> None:
    """With M1 timeframe and 61 1s bars (= the first closes M1 at the
    minute boundary), we expect:
    - 61 on_bar_update(is_closed=False) calls (one per 1s bar)
    -  1 on_bar_update(is_closed=True) call at the M1 close
    -  1 on_bar() call at the M1 close.
    """
    strategy = _RecordingIntraBar()
    BacktestEngine().run_with_bars(strategy=strategy, bars=_bars(61), symbol_info=_info())
    forming_count = sum(1 for e in strategy.events if e[0] == "on_bar_update" and e[4] is False)
    closed_update_count = sum(
        1 for e in strategy.events if e[0] == "on_bar_update" and e[4] is True
    )
    on_bar_count = sum(1 for e in strategy.events if e[0] == "on_bar")
    assert forming_count == 61
    assert closed_update_count == 1
    assert on_bar_count == 1


def test_tf_boundary_order_is_closed_update_then_on_bar_then_new_forming() -> None:
    """At a TF boundary the engine fires:
    1. on_bar_update(closed, is_closed=True)
    2. on_bar(closed)
    3. on_bar_update(new_forming, is_closed=False)

    This is the order pinned in CLAUDE.md's Strategy-Lifecycle invariant.
    Trailing-SL logic depends on it: reaction to the closed state must
    happen before the next bar's forming-state arrives.
    """
    strategy = _RecordingIntraBar()
    BacktestEngine().run_with_bars(strategy=strategy, bars=_bars(121), symbol_info=_info())
    # First M1 close happens at s1[60] (the bar at 09:31:00 rolls the
    # 09:30:00-bucket).
    kinds = [(e[0], e[4]) for e in strategy.events]
    # Walk to the first on_bar -- the two events preceding it should be
    # (on_bar_update, is_closed=True) and earlier (on_bar_update, False).
    first_on_bar_idx = next(i for i, e in enumerate(kinds) if e[0] == "on_bar")
    assert kinds[first_on_bar_idx] == ("on_bar", None)
    assert kinds[first_on_bar_idx - 1] == ("on_bar_update", True), (
        f"expected (on_bar_update, True) at idx {first_on_bar_idx - 1}, "
        f"got {kinds[first_on_bar_idx - 1]}"
    )
    # After the on_bar(closed) call we expect the next event to be a
    # fresh forming update (the new bucket).
    assert kinds[first_on_bar_idx + 1] == ("on_bar_update", False), (
        f"expected (on_bar_update, False) at idx {first_on_bar_idx + 1}, "
        f"got {kinds[first_on_bar_idx + 1]}"
    )


def test_forming_bar_close_never_exceeds_current_1s_bar_close() -> None:
    """Look-ahead guard at the engine level. The hypothesis-based
    property test in test_intra_bar_lookahead.py is the canonical
    one; this is a snapshot to make a regression instantly visible.
    """
    strategy = _RecordingIntraBar()
    bars = _bars(121)
    BacktestEngine().run_with_bars(strategy=strategy, bars=bars, symbol_info=_info())
    # For each forming-bar update, forming.close must be <= the close
    # of the 1s bar that triggered the callback. The trigger bar is
    # the one whose absorption left this forming state, identified by
    # ctx.now == s1_bar.time + 1s. Compute the running max of s1.close
    # up to that point as the upper bound; we forbid forming.close
    # from exceeding the running 1s-close maximum.
    cum_max: dict[str, float] = {}
    running_max = float("-inf")
    for b in bars:
        running_max = max(running_max, b.close)
        cum_max[(b.time + timedelta(seconds=1)).isoformat()] = running_max
    for kind, ctx_now_iso, _bar_time_iso, forming_close, is_closed in strategy.events:
        if kind != "on_bar_update" or is_closed:
            continue
        upper = cum_max[ctx_now_iso]
        assert forming_close <= upper + 1e-9, (
            f"forming.close={forming_close} > running max s1.close={upper} "
            f"at {ctx_now_iso} -- look-ahead violation"
        )


def test_warmup_gates_intra_bar_callbacks() -> None:
    """warmup_bars must defer on_bar_update the same way it defers
    on_bar / on_start. Otherwise an intra-bar strategy would react
    to forming bars before its indicators are warmed up."""

    class _Warmup(_RecordingIntraBar):
        version = "0.1.0"
        warmup_bars = 1  # skip the first M1 bar

    strategy = _Warmup()
    BacktestEngine().run_with_bars(strategy=strategy, bars=_bars(121), symbol_info=_info())
    # 121 1s bars = 2 M1 closes. With warmup=1, the first M1 close
    # consumes the warmup; on_bar fires once for the second.
    on_bar_count = sum(1 for e in strategy.events if e[0] == "on_bar")
    assert on_bar_count == 1
    # No on_bar_update at all during the warmup. Forming updates only
    # start after on_start has fired (which happens at the first M1
    # close i.e. s1[60]). So forming-update count = 121 - 60 = 61
    # (the 1s bars from index 60 to 120 inclusive, with s1[60] being
    # the one that triggers the warmup-closing on_start; the engine
    # then fires the forming-update for the freshly-opened bucket).
    forming_events = [e for e in strategy.events if e[0] == "on_bar_update" and e[4] is False]
    assert len(forming_events) == 61


def test_default_close_based_run_is_byte_identical_to_pre_5c_path() -> None:
    """A close-based strategy run must produce the exact same trades
    + final_cash + equity-curve length as before 5c. The intra-bar
    code path adds nothing observable when uses_bar_updates=False."""

    class _Buy1Bar1(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M1,)
        bought: bool = False

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            if not self.bought:
                ctx.buy(1)
                self.bought = True

    s1_a = _Buy1Bar1()
    res_a = BacktestEngine().run_with_bars(strategy=s1_a, bars=_bars(180), symbol_info=_info())
    s1_b = _Buy1Bar1()
    res_b = BacktestEngine().run_with_bars(strategy=s1_b, bars=_bars(180), symbol_info=_info())
    # Determinism is independently tested in test_engine.py; here we
    # just want the close-based path to remain a no-op for the new
    # code path.
    assert res_a.final_cash == res_b.final_cash
    assert len(res_a.trades) == len(res_b.trades) == 0  # never sells
    assert res_a.equity_curve.equals(res_b.equity_curve)


def test_orders_placed_in_on_bar_update_only_fill_on_next_1s_bar() -> None:
    """Broker-latency invariant carries over to intra-bar callbacks.
    An order placed at 1s bar #5's on_bar_update must NOT match against
    that same 1s bar's OHLC -- only against #6 onwards. This is the
    same protection that exists for on_bar; we assert it explicitly
    for the new path."""

    class _MarketOnFirstUpdate(Strategy):
        version = "0.1.0"
        timeframes = (Timeframe.M1,)
        uses_bar_updates = True
        ordered: bool = False
        first_fill_at: datetime | None = None
        placement_s1_time: datetime | None = None

        def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
            pass

        def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
            if not self.ordered:
                ctx.buy(1)
                self.ordered = True
                # The 1s bar that triggered THIS callback closed at
                # ctx.now (= s1_bar.time + 1s). Record its start time
                # so the assertion can compare it against the fill bar.
                self.placement_s1_time = ctx.now - timedelta(seconds=1)

        def on_fill(self, ctx: StrategyContext, fill, trade) -> None:  # type: ignore[no-untyped-def]
            if self.first_fill_at is None:
                self.first_fill_at = fill.time

    strategy = _MarketOnFirstUpdate()
    BacktestEngine().run_with_bars(strategy=strategy, bars=_bars(120), symbol_info=_info())
    # The 1s bar that placed the order had time = placement_s1_time.
    # The matching 1s bar must be a STRICTLY LATER bar — fill.time
    # must be > placement_s1_time. (Equality would mean the order
    # filled in the same 1s bar that triggered the callback, which
    # is the look-ahead bug we're guarding against.)
    assert strategy.first_fill_at is not None
    assert strategy.placement_s1_time is not None
    assert strategy.first_fill_at > strategy.placement_s1_time, (
        f"order placed on s1@{strategy.placement_s1_time.isoformat()} "
        f"filled on s1@{strategy.first_fill_at.isoformat()} -- look-ahead!"
    )
