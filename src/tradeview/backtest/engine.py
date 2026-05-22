"""Backtest engine — event-loop over 1s bars.

This module is the contract surface described in
`docs/backtest-semantics.md` made executable. Per the latency invariant,
the loop performs **exactly** this sequence per 1s bar:

    1. match(bar_1s, pending_orders) → fills
    2. for fill in fills: broker.apply_fill(fill); event_log.order_filled(...)
    3. push 1s bar into each BarBuilder; for any higher-TF bar that closes:
         - record it in ctx history
         - event_log.bar_close(...)
         - strategy.on_bar(ctx, closed_bar)
    4. record equity snapshot at bar.close

Orders placed inside `on_bar` carry `order.time = ctx.now`, which equals
the close-time of the bar that triggered the callback (also the
**start** of the next 1s bar). They are matched only against bars with
`bar.time >= order.time`, so the earliest they can fill is the next 1s
bar. This is the explicit broker-latency invariant.

`run_with_bars` is the sync, in-memory entry point — snapshot tests use
it directly with hand-crafted bar sequences. `run` is the async wrapper
that fetches bars from `BarRepository` and feeds them in. Both produce
identical `BacktestResult` objects given identical inputs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import polars as pl

from tradeview.backtest.broker import SimulatedBroker
from tradeview.backtest.commission import CommissionModel, PerContract
from tradeview.backtest.event_log import EventLog
from tradeview.backtest.matching import match_orders
from tradeview.backtest.metrics import (
    avg_loss,
    avg_win,
    calmar,
    drawdown_stats,
    max_drawdown,
    profit_factor,
    sharpe,
    sortino,
    win_rate,
)
from tradeview.backtest.slippage import FixedTickSlippage, SlippageModel
from tradeview.backtest.types import Fill, OrderSide, OrderStatus, OrderType, Position, Trade
from tradeview.data.aggregation.bar_builder import BarBuilder
from tradeview.data.aggregation.tick_aggregator import TickAggregator
from tradeview.data.types import Bar, SymbolInfo, Timeframe
from tradeview.indicators.base import IndicatorCache
from tradeview.strategy.context import BacktestContext

if TYPE_CHECKING:
    from tradeview.data.storage.repository import BarRepository
    from tradeview.strategy.base import Strategy

__all__ = ["BACKTEST_ENGINE_VERSION", "BacktestEngine", "BacktestResult"]

BACKTEST_ENGINE_VERSION = "1.0.0"
"""Semantic version of the backtest engine's observable behaviour.

Bumped whenever the matching loop, broker rules, slippage/commission
semantics, or metric formulas change in a way that would alter the
output of an existing strategy on existing data. Used as a cache-key
ingredient (`Trial.cache_key`) and persisted on each optimizer run
(`optimizer_runs.engine_version`) — a resume against a row with a
different value hard-fails via `OptimizerResumeError`, since silently
mixing pre- and post-bump trials would corrupt the comparison.
"""


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Output of one engine run. Frozen — callers can keep references safely.

    ``indicator_cache`` carries the live indicator instances the
    strategy used during the run. Phase 5 replay reaches into it to
    recompute per-bar series via ``batch_compute`` so the overlay can
    follow the playback cursor without re-running the strategy.
    """

    equity_curve: pl.DataFrame
    trades: list[Trade]
    event_log: EventLog
    metrics: dict[str, float | None]
    final_position: Position
    final_cash: float
    indicator_cache: IndicatorCache | None = None


@dataclass(slots=True)
class BacktestEngine:
    """Single-symbol backtest engine.

    Construct once per run-set; `run_with_bars` and `run` are stateless
    across calls (each invocation builds a fresh broker / context / log).
    """

    repo: BarRepository | None = None

    async def run(
        self,
        strategy: Strategy,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        initial_cash: float = 100_000.0,
        slippage: SlippageModel | None = None,
        commission: CommissionModel | None = None,
        close_open_positions_at_end: bool = False,
    ) -> BacktestResult:
        if self.repo is None:
            raise RuntimeError("BacktestEngine.run requires a BarRepository; got None")
        info = await self.repo.symbol_info(symbol)
        bars_df = await self.repo.get_bars(symbol, Timeframe.S1, start, end)
        bars = list(TickAggregator.iter_bars(bars_df))
        return self.run_with_bars(
            strategy=strategy,
            bars=bars,
            symbol_info=info,
            initial_cash=initial_cash,
            slippage=slippage,
            commission=commission,
            close_open_positions_at_end=close_open_positions_at_end,
        )

    def run_with_bars(  # noqa: PLR0912, PLR0915
        self,
        strategy: Strategy,
        bars: Sequence[Bar],
        symbol_info: SymbolInfo,
        *,
        initial_cash: float = 100_000.0,
        slippage: SlippageModel | None = None,
        commission: CommissionModel | None = None,
        close_open_positions_at_end: bool = False,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> BacktestResult:
        """Pure, sync entry point. Snapshot tests use this with hand-crafted
        bar sequences; production callers go through `run` which fetches
        from the repository."""
        if Timeframe.S1 in strategy.timeframes:
            raise ValueError(
                "Strategy.timeframes must not include S1 in Phase 2; "
                "S1 is the matching atom, not a callback timeframe."
            )

        point_value = symbol_info.tick_value / symbol_info.tick_size
        slippage_model: SlippageModel = slippage if slippage is not None else FixedTickSlippage(0)
        commission_model: CommissionModel = (
            commission if commission is not None else PerContract(0.0)
        )

        broker = SimulatedBroker(
            symbol=symbol_info.symbol,
            point_value=point_value,
            tick_size=symbol_info.tick_size,
            initial_cash=initial_cash,
            commission=commission_model,
        )
        event_log = EventLog()
        ctx = BacktestContext(
            broker=broker,
            allowed_timeframes=tuple(strategy.timeframes),
            event_log=event_log,
        )
        builders: dict[Timeframe, BarBuilder] = {
            tf: BarBuilder(symbol=symbol_info.symbol, timeframe=tf) for tf in strategy.timeframes
        }
        # Hoist per-1s work out of the loop. `builders` is built once and
        # never mutated, so iterating its values via a stable tuple skips
        # the per-1s `dict.values()` call (~2.5 s tottime / 7-day profile)
        # and lets us pre-sort the timeframes for the Phase-5c forming-bar
        # callback without a per-iteration `sorted(...)` allocation.
        builder_list: tuple[BarBuilder, ...] = tuple(builders.values())
        sorted_tfs: tuple[Timeframe, ...] = tuple(
            sorted(strategy.timeframes, key=lambda t: t.seconds)
        )
        # When the strategy declares only one timeframe (the common case —
        # AsiaFakeout, SMA-crossover, all Phase-2/3 examples), the
        # `closed_bars.sort(...)` after `push_bar` is a no-op sort of a 0-
        # or 1-element list. Skip it entirely; we'd still need the sort for
        # multi-TF strategies (where M1 callbacks must precede M5 callbacks
        # on the same s1 tick).
        needs_closed_sort: bool = len(builder_list) > 1
        # Cache once: per-1s attribute lookups on strategy/symbol_info.
        uses_bar_updates: bool = strategy.uses_bar_updates
        tick_size_local: float = symbol_info.tick_size

        # Equity snapshots: one per 1s bar, recorded at bar.close. Reuse a
        # single list across iterations; `.clear()` is not needed because
        # we extend per-iteration. Pre-allocate to len(bars) — Python lists
        # don't actually pre-size, but reserving via `[None] * n` with
        # indexed assignment beats `.append` for 1217k+ calls (the top
        # tottime line in the profile at 5.5 s).
        n_bars_total = len(bars)
        # Pre-allocate; sentinel `datetime.min` is overwritten on every
        # iteration before `equity_curve` reads the slot. The buffers are
        # always the same length as `bars`.
        _epoch_sentinel = datetime.min
        equity_times: list[datetime] = [_epoch_sentinel] * n_bars_total
        equity_values: list[float] = [0.0] * n_bars_total
        # Reused buffer for the per-1s closed-bar collection (1-element 99.7 %
        # of the time on an M5 strategy; staying out of `[]` allocation
        # saves ~1.0 s tottime / 7-day profile).
        closed_bars_buf: list[Bar] = []

        # Optional warm-up: run the engine internals (matching is no-op since
        # nothing is pending, builders absorb bars, equity snapshots happen)
        # without firing any strategy callback for the first `warmup_bars`
        # *higher-TF callbacks*. We count callbacks-of-the-first-declared-TF
        # since that's what `Strategy.warmup_bars` documents.
        warmup_tf = strategy.timeframes[0] if strategy.timeframes else None
        warmup_remaining = strategy.warmup_bars

        # Strategy.on_start - runs after any warmup, before live callbacks.
        # If warmup_bars == 0, this fires right at the start of the run.
        on_start_fired = False
        if warmup_remaining == 0:
            if bars:
                ctx.set_clock(bars[0].time)
                ctx.set_mark_price(bars[0].open)
            strategy.on_start(ctx)
            on_start_fired = True

        total_bars = len(bars)
        # Report progress at most ~100 times per run so the callback cost
        # stays a rounding error even on 8M-bar runs. The signal cadence is
        # ceil(total/100); the UI smooths the progress bar anyway.
        progress_step = max(1, total_bars // 100)

        for bar_idx, s1_bar in enumerate(bars):
            ctx.set_clock(s1_bar.time)
            ctx.set_mark_price(s1_bar.close)

            # 1. Match orders whose place-time is at or before this bar's
            # start. New orders placed during this iteration's on_bar will
            # have time == s1_bar.time + tf.seconds (the close of their
            # triggering higher-TF bar), which is strictly greater than this
            # s1_bar.time, so they're excluded — the latency invariant.
            # Fast-path: no live orders ⇒ nothing to match. Skips the
            # pending_orders list materialisation (one list per 1s — costly
            # on long runs where the strategy is flat 99 % of the time).
            if broker._pending_ids:
                eligible = [o for o in broker.pending_orders if o.time <= s1_bar.time]
                raw_fills = match_orders(
                    s1_bar,
                    eligible,
                    slippage=slippage_model,
                    tick_size=tick_size_local,
                )
            else:
                raw_fills = []
            # Conservative same-bar conflict: when SL (STOP) and TP (LIMIT) of
            # the same bracket both produce fills in this bar, fill SL first
            # so its OCO sibling cancellation skips the TP. Order: STOP →
            # STOP_LIMIT → MARKET → LIMIT.
            raw_fills.sort(key=lambda f: _fill_priority(broker, f.order_id))
            for raw in raw_fills:
                order = broker.get_order(raw.order_id)
                if order is None or order.status is not OrderStatus.PENDING:
                    # OCO sibling already cancelled this one — skip.
                    continue
                commission_charged = commission_model.charge(
                    raw.side, raw.qty, raw.price, point_value
                )
                fill = Fill(
                    order_id=raw.order_id,
                    time=raw.time,
                    symbol=raw.symbol,
                    side=raw.side,
                    qty=raw.qty,
                    price=raw.price,
                    commission=commission_charged,
                    slippage=raw.slippage,
                )
                prev_qty = broker.position.qty
                trade = broker.apply_fill(fill)
                new_qty = broker.position.qty
                event_log.order_filled(
                    fill.time,
                    {
                        "order_id": fill.order_id,
                        "side": fill.side.value,
                        "qty": fill.qty,
                        "price": fill.price,
                        "commission": fill.commission,
                        "slippage": fill.slippage,
                    },
                )
                # Strategy.on_fill — skipped during warmup. Reversals are
                # split into two callbacks: (closing-fill, trade) then
                # (opening-fill, None), per the Phase-3 spec.
                if on_start_fired:
                    _fire_on_fill(
                        strategy=strategy,
                        ctx=ctx,
                        fill=fill,
                        trade=trade,
                        prev_qty=prev_qty,
                        new_qty=new_qty,
                    )

            # 2. Push bar through higher-TF builders. Reuse the buffer
            # across iterations; on M5-only strategies this is empty 299
            # out of 300 1s ticks, so the per-iteration `.clear()` is
            # cheaper than re-creating `[]`.
            closed_bars = closed_bars_buf
            closed_bars.clear()
            for builder in builder_list:
                closed = builder.push_bar(s1_bar)
                if closed is not None:
                    closed_bars.append(closed)
            # Deterministic callback ordering: smallest TF first so an M1
            # callback that places an order can run before an M5 callback
            # that fires in the same tick. For single-TF strategies the
            # sort is a no-op of an at-most-1-element list — hoisted check.
            if needs_closed_sort and len(closed_bars) > 1:
                closed_bars.sort(key=lambda b: b.timeframe.seconds)

            for closed in closed_bars:
                callback_time = closed.time + timedelta(seconds=closed.timeframe.seconds)
                ctx.set_clock(callback_time)
                ctx.set_mark_price(closed.close)
                ctx.record_bar(closed)
                # Update indicator cache for every closed higher-TF bar,
                # regardless of warmup state — that's the point of warmup.
                ctx.indicator_cache.update_for_bar(closed)
                event_log.bar_close(
                    callback_time,
                    {
                        "symbol": closed.symbol,
                        "timeframe": closed.timeframe.value,
                        "open": closed.open,
                        "high": closed.high,
                        "low": closed.low,
                        "close": closed.close,
                    },
                )
                # Warmup countdown: only bars of the strategy's first
                # declared timeframe count down `warmup_remaining`.
                if not on_start_fired:
                    if warmup_tf is not None and closed.timeframe is warmup_tf:
                        warmup_remaining -= 1
                        if warmup_remaining <= 0:
                            strategy.on_start(ctx)
                            on_start_fired = True
                    continue
                # Phase 5c: opt-in intra-bar callback fires with
                # is_closed=True immediately before the classic on_bar.
                # This is the "final form of the bar" signal — Trailing-SL
                # logic reacts here. Skipped silently for the default
                # close-based path (uses_bar_updates=False).
                if uses_bar_updates:
                    strategy.on_bar_update(ctx, closed, is_closed=True)
                strategy.on_bar(ctx, closed)

            # 2b. Phase 5c: per-1s forming-bar updates for every TF the
            # strategy subscribes to. Fires AFTER any closed-bar events
            # for this 1s iteration so the order at a TF boundary is:
            # on_bar_update(closed, is_closed=True) → on_bar(closed) →
            # on_bar_update(new_forming, is_closed=False). See CLAUDE.md's
            # Strategy-Lifecycle invariant.
            #
            # `builder.current()` returns the post-push_bar bucket — the
            # newly-opened one when a roll-over happened, the same one
            # otherwise. close is always the last *completed* 1s tick
            # (this s1_bar.close), never future data.
            #
            # Skipped silently:
            # - when the strategy doesn't opt in (uses_bar_updates=False),
            # - during warmup (on_start_fired=False),
            # - when current() returns None (no state yet — first 1s bar
            #   of the run, before any bucket exists).
            if uses_bar_updates and on_start_fired:
                for tf in sorted_tfs:
                    tf_builder = builders.get(tf)
                    if tf_builder is None:
                        continue
                    forming = tf_builder.current()
                    if forming is None:
                        continue
                    # Clock is the s1_bar's close — the latest data the
                    # strategy is allowed to see in this callback.
                    ctx.set_clock(s1_bar.time + timedelta(seconds=1))
                    ctx.set_mark_price(s1_bar.close)
                    strategy.on_bar_update(ctx, forming, is_closed=False)

            # 3. Equity snapshot at the close of this 1s bar. Pre-sized
            # list + indexed assignment beats `.append` (top tottime line
            # in the pre-opt profile at 5.5 s for 604k iterations).
            equity_times[bar_idx] = s1_bar.time + timedelta(seconds=1)
            equity_values[bar_idx] = broker.equity(mark_price=s1_bar.close)

            if progress_callback is not None and (
                bar_idx % progress_step == 0 or bar_idx == total_bars - 1
            ):
                progress_callback(bar_idx + 1, total_bars)

        # End of bars: optionally flatten open positions at the last close.
        if close_open_positions_at_end and not broker.position.is_flat():
            last_close = bars[-1].close if bars else 0.0
            _force_flatten(broker, last_close, event_log, bars[-1].time if bars else datetime.min)

        # on_stop pairs with on_start; if warmup never completed (bar
        # sequence shorter than warmup_bars callbacks of the primary TF),
        # neither fires — the strategy didn't get to "see" the run.
        if on_start_fired:
            strategy.on_stop(ctx)

        equity_curve = pl.DataFrame(
            {"time": equity_times, "equity": equity_values},
            schema={"time": pl.Datetime("us", "UTC"), "equity": pl.Float64()},
        )
        metrics = _compute_metrics(equity_curve, broker.trades)

        return BacktestResult(
            equity_curve=equity_curve,
            trades=broker.trades,
            event_log=event_log,
            metrics=metrics,
            final_position=broker.position,
            final_cash=broker.cash,
            indicator_cache=ctx.indicator_cache,
        )


# ─── helpers ────────────────────────────────────────────────────────────────


_FILL_PRIORITY: dict[OrderType, int] = {
    OrderType.STOP: 0,
    OrderType.STOP_LIMIT: 1,
    OrderType.MARKET: 2,
    OrderType.LIMIT: 3,
}


def _fill_priority(broker: SimulatedBroker, order_id: int) -> int:
    o = broker.get_order(order_id)
    if o is None:
        return 99
    return _FILL_PRIORITY.get(o.type, 99)


def _fire_on_fill(
    *,
    strategy: Strategy,
    ctx: BacktestContext,
    fill: Fill,
    trade: Trade | None,
    prev_qty: int,
    new_qty: int,
) -> None:
    """Dispatch `Strategy.on_fill`. Reversals (position flipped sign in a
    single fill) are split into two callbacks: a closing fill carrying the
    Trade, followed by an opening fill with trade=None. Other fills fire
    exactly once with the raw `fill` and `trade`."""
    is_reversal = prev_qty != 0 and new_qty != 0 and (prev_qty > 0) != (new_qty > 0)
    if not is_reversal:
        strategy.on_fill(ctx, fill, trade)
        return

    close_qty = abs(prev_qty)
    open_qty = fill.qty - close_qty
    close_fill = Fill(
        order_id=fill.order_id,
        time=fill.time,
        symbol=fill.symbol,
        side=fill.side,
        qty=close_qty,
        price=fill.price,
        commission=fill.commission,
        slippage=fill.slippage,
    )
    open_fill = Fill(
        order_id=fill.order_id,
        time=fill.time,
        symbol=fill.symbol,
        side=fill.side,
        qty=open_qty,
        price=fill.price,
        commission=0.0,
        slippage=fill.slippage,
    )
    strategy.on_fill(ctx, close_fill, trade)
    strategy.on_fill(ctx, open_fill, None)


def _compute_metrics(
    equity_curve: pl.DataFrame,
    trades: list[Trade],
) -> dict[str, float | None]:
    dd = drawdown_stats(equity_curve)
    return {
        "sharpe": sharpe(equity_curve),
        "sortino": sortino(equity_curve),
        "calmar": calmar(equity_curve),
        "max_drawdown": max_drawdown(equity_curve),
        "drawdown_duration_seconds": dd.duration_seconds,
        "win_rate": win_rate(trades),
        "profit_factor": profit_factor(trades),
        "avg_win": avg_win(trades),
        "avg_loss": avg_loss(trades),
        "num_trades": float(len(trades)),
    }


def _force_flatten(
    broker: SimulatedBroker,
    last_close: float,
    event_log: EventLog,
    when: datetime,
) -> None:
    """Synthesise a market fill that closes any remaining net position at
    `last_close`. Used only when `close_open_positions_at_end=True`."""
    pos = broker.position
    if pos.is_flat():
        return
    side_to_close = OrderSide.SELL if pos.qty > 0 else OrderSide.BUY
    fill = Fill(
        order_id=-1,  # synthetic id, no Order parent
        time=when,
        symbol=broker.symbol,
        side=side_to_close,
        qty=abs(pos.qty),
        price=last_close,
        commission=broker.commission_model.charge(
            side_to_close, abs(pos.qty), last_close, broker.point_value
        ),
        slippage=0.0,
    )
    broker.apply_fill(fill)
    event_log.order_filled(
        when,
        {
            "order_id": -1,
            "side": fill.side.value,
            "qty": fill.qty,
            "price": fill.price,
            "commission": fill.commission,
            "synthetic": "force_flatten_at_end",
        },
    )
