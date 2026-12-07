# Backtest Semantics

The backtest engine is the most error-prone part of any quant system. Off-by-one,
look-ahead bias, ambiguous intra-bar order matching, and equity accounting drift
are all *expensive* bugs — they make a losing strategy look profitable in test
and the gap appears in live.

This document is the **single source of truth** for the engine's contract. Every
non-trivial change to `tickforge.backtest` must keep the rules below intact, and
every behaviour-changing PR must update this file in lock-step.

## Event-loop ordering

For each 1-second bar in chronological order, the engine performs **exactly**
this sequence:

```
1. match(bar_1s, pending_orders)   → list[Fill]
2. for fill in fills:
       broker.apply_fill(fill)
       event_log.append(ORDER_FILLED, …)
       # bracket children may be created here
3. for tf in strategy.timeframes:
       closed = bar_builders[tf].push_bar(bar_1s)
       if closed is not None:
           event_log.append(BAR_CLOSE, closed)
           strategy.on_bar(ctx, closed)
4. record equity snapshot at bar_1s.close
```

**Latency invariant.** An order placed inside `strategy.on_bar(...)` is eligible
to match against the **next** 1-second bar at the earliest — never the current
one. This models the broker round-trip realistically: a strategy sees a bar
close at time T, sends an order, and that order arrives at the matching engine
strictly after T. Backtests that fill orders inside the same bar that emitted
them produce optimistic results — we refuse this.

## Strategy callbacks

* `on_bar(ctx, bar)` is called only for **closed** bars whose timeframe appears
  in `strategy.timeframes`. The strategy never sees the still-forming bar.
  Higher-TF bars only (M1, M5, M15). S1 is handled by the matching layer and
  is not exposed as `on_bar`.
* `on_start(ctx)` runs once before the first 1-second bar.
* `on_end(ctx)` runs once after the last 1-second bar.
* End-of-data does **not** fire `on_bar` on a force-flushed partial bucket.
  The boundary isn't proven by a next-bucket tick — in live the callback
  wouldn't fire either, so the backtest must not lie.
* End-of-data does **not** automatically close open positions. The final equity
  reflects unrealized P&L on whatever is held. Override with
  `BacktestEngine.run(..., close_open_positions_at_end=True)` (default `False`).
  Force-closing would be a backtest lie too.

## Order matching against 1-second OHLC

The 1s OHLC is the atom of matching. Within a single 1s bar we don't know the
path between open / high / low / close, so we apply **standard conservative**
fill rules and document every edge case.

For every fill, the price is clamped into `[bar.low, bar.high]` after slippage
is applied — the invariant `bar.low ≤ fill.price ≤ bar.high` holds for every
order type and is enforced by a hypothesis property test.

### Market

* Fill at `bar.open` of the bar that follows the bar in which the order was
  placed (latency invariant).
* Apply slippage in the direction of the trade (buy → fill higher, sell → fill
  lower).

### Limit Buy at L

| `bar.open` | `bar.low` | Outcome              | Fill price |
|------------|-----------|----------------------|------------|
| `open ≤ L` | any       | gap through, favourable | `bar.open` |
| `open > L` | `low ≤ L` | crossed intrabar     | `L`        |
| `open > L` | `low > L` | no touch             | no fill    |

### Limit Sell at L

| `bar.open` | `bar.high` | Outcome              | Fill price |
|------------|------------|----------------------|------------|
| `open ≥ L` | any        | gap through, favourable | `bar.open` |
| `open < L` | `high ≥ L` | crossed intrabar     | `L`        |
| `open < L` | `high < L` | no touch             | no fill    |

### Stop Buy at S (buy when market rises to S)

| `bar.open` | `bar.high` | Outcome                | Fill price |
|------------|------------|------------------------|------------|
| `open ≥ S` | any        | gap up past stop       | `bar.open` (slippage against us) |
| `open < S` | `high ≥ S` | triggered intrabar     | `S` (plus configured slippage)   |
| `open < S` | `high < S` | not triggered          | no fill    |

### Stop Sell at S (sell when market falls to S)

| `bar.open` | `bar.low`  | Outcome                | Fill price |
|------------|------------|------------------------|------------|
| `open ≤ S` | any        | gap down past stop     | `bar.open` (slippage against us) |
| `open > S` | `low ≤ S`  | triggered intrabar     | `S` (plus configured slippage)   |
| `open > S` | `low > S`  | not triggered          | no fill    |

### Stop-Limit

Two-stage. The stop trigger uses the Stop-Buy / Stop-Sell rules above; once
triggered, the order becomes a Limit and is matched in the same or a later
bar by the Limit rules. If the stop triggers but the limit can't fill in the
same bar, the limit remains pending.

## Slippage and cancelled brackets

Slippage applies to market and stop orders only; limit and stop-limit orders
never fill worse than their limit. When a fill flattens or reverses the
position, the stop-loss and take-profit orders of the closed position are
cancelled. A partial close shrinks them to the remaining size, oldest
bracket first. Sharpe, Sortino and Calmar are computed from daily returns.

## Bracket orders (entry + stop-loss + take-profit)

Submitted atomically via `ctx.submit_bracket(...)`. Behaviour:

1. The entry order joins the pending queue. The stop-loss and take-profit
   children are **inactive** until the parent fills.
2. When the parent fills, the broker creates the two children as pending
   orders. They are eligible from the next 1s bar onward (latency invariant
   applies to them too).
3. The children are linked One-Cancels-Other (OCO). When one fills, the other
   is cancelled. Both events go to the event log.
4. If the parent is a limit/stop that never fills, the children never activate.
   Cancelling the parent also cancels the children.

### Same-bar conflict

If a 1s bar's OHLC touches **both** stop-loss and take-profit prices, we take
the **stop-loss** (conservative, worse for us). Path is unknown intrabar, and
assuming the better outcome would be wishful thinking. Symmetric for long /
short:

* **Long**: SL < entry < TP. `bar.low ≤ SL` AND `bar.high ≥ TP` → fill SL.
* **Short**: TP < entry < SL. `bar.low ≤ TP` AND `bar.high ≥ SL` → fill SL.

### Modifying SL / TP (Phase 5c+)

`ctx.modify_sl(parent_id, new_sl)` and `ctx.modify_tp(parent_id, new_tp)` mutate
the active bracket child's price and refresh its `order.time` to `ctx.now`. The
look-ahead and "old vs new could both have fired" conflicts that one might
worry about are **structurally impossible** under the engine loop, not just
defended against — they collapse because of the ordering pinned in CLAUDE.md →
Strategy-Lifecycle:

1. Per 1s bar, **matching** runs first using the current pending state.
2. Strategy callbacks (`on_bar`, `on_bar_update`) run **after** matching.
3. A modify call can therefore only happen on a child that **wasn't filled** by
   step 1 — if the old price had triggered, the child is already FILLED, its
   OCO sibling CANCELLED, and `modify_*` raises `ValueError`.
4. The new price takes `order.time = ctx.now = s1_bar.time + 1s`, so the next
   matching pass (the *following* 1s bar) is the first one eligible to fill at
   the new price — never the bar the modify happened in.

The conservative "take the worse fill" rule from `Same-bar conflict` above
applies between SL and TP of one bracket; it doesn't extend to old/new of one
modified child because that pair can never coexist as pending in the same
match call.

## Slippage and commission

Slippage is applied to the *reference* fill price (the open, the limit, or the
stop) in the direction unfavourable to the trade.

* `FixedTickSlippage(ticks)` — adds / subtracts `ticks * tick_size` per fill.
* `VolumeProportionalSlippage(base_ticks, scale)` — uses `bar.volume` if
  present, otherwise falls back to `FixedTickSlippage(base_ticks)`. Phase 2
  default falls back when volume is `None` (Dukascopy).

Commission is added to total round-trip cost; it lives in cash, not in fill
price, so per-trade P&L analysis can still see the clean fill price.

* `PerContract(rate)` — `rate * |qty|` per fill.
* `PerTrade(rate)` — `rate` flat per fill.
* `PercentOfNotional(rate)` — `rate * fill_price * |qty| * point_value`.

## Cash, P&L, and equity

The engine uses **netting per symbol**. A buy of 3 contracts followed by a sell
of 2 leaves a net position of +1, not a parallel long-3 and short-2.

Phase 2 simplification: **infinite leverage**, no margin checks. `initial_cash`
(default `100_000`) is a bookkeeping anchor, not a constraint. A real risk
engine with margin and Reg-T checks lands in **Phase 7** before any live
trading. This is recorded explicitly in `progress.md`.

### Equity accounting

There is exactly **one** way the engine accounts for money:

```
cash starts at initial_cash
on every fill:
    cash -= fill.price * fill.qty * point_value * fill.side_sign      # exposure change
    cash -= commission(fill)                                          # commission booked into cash
    if fill closes / reduces position:
        cash += realized_pnl                                          # realized booked into cash
position records: net_qty, avg_entry_price

at any moment:
    unrealized = (mark_price - avg_entry_price) * net_qty * point_value
    equity = cash + unrealized
```

**Do not** maintain a separate `sum_of_realized` and add it on top — that
double-counts because realized P&L is already inside `cash`. This is the most
common backtest accounting bug; the hypothesis property
`test_equity_matches_initial_plus_total_pnl` guards against it.

Independent check, computed from the trade history rather than the cash
counter:

```
equity_check = initial_cash + Σ(round_trip_pnl) − Σ(commission) + current_unrealized
```

The property `equity == equity_check` must hold on every bar. Any drift is a
bug.

`point_value = tick_value / tick_size` (from `SymbolInfo`). For ES with
`tick_size=0.25` and `tick_value=12.50`, `point_value = 50` — a 1-point move
on one contract is $50.

## Look-ahead prevention

The strategy never receives a `BarRepository`. It receives a `StrategyContext`
whose read methods are:

* `ctx.history(timeframe, n)` — the last `n` closed bars of `timeframe`,
  ending strictly before `ctx.now`. `n` is bounded by what's been observed
  so far in this run; asking for more returns fewer.
* `ctx.current_bar(timeframe)` — the most recent **closed** bar of `timeframe`,
  same time bound. Never the still-forming one.

`ctx.now` is the close time of the bar that just triggered `on_bar`. A
hypothesis property test asserts that for every callback,
`ctx.history(tf, n)['time'].max() < ctx.now`.

## Determinism

Two runs with the same `(strategy class, strategy params, symbol, time range,
initial cash, slippage, commission)` produce **bit-identical**:

* `BacktestResult.equity_curve`
* `BacktestResult.trades`
* `BacktestResult.metrics`
* `BacktestResult.event_log`

The same-data-different-strategy-class test asserts that two strategy classes
implementing the same logic on the same data produce identical metrics.

## Event log

Append-only, in-memory by default. `EventLog.to_jsonl(path)` and
`EventLog.to_parquet(path)` are sinks for replay (Phase 5) and post-hoc
analysis. Streaming writes during the run are out of scope for Phase 2 (YAGNI);
the constructor accepts a `flush_strategy=EventLogFlushStrategy.AT_END`
parameter as a forward-compatible hook.
