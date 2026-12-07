"""Pure order-matching against 1-second OHLC.

The single entry point `match_orders(bar, pending, slippage, tick_size)` is a
pure function: it does not mutate `pending` and returns a list of `Fill`s. The
broker layer applies these fills, advances order state, and handles bracket
OCO linkage.

The decision tables are mirrored verbatim from `docs/backtest-semantics.md` —
that doc is the spec, this module is the implementation. Don't change one
without the other.

Conservative fill rules summarised:

* **Market** → fill at `bar.open` (plus slippage in the trade's direction).
* **Limit** → if the bar gaps past the limit at the open, fill at the open
  (favourable); else if the bar reaches the limit intrabar, fill at the limit;
  else no fill.
* **Stop** → if the bar gaps past the stop at the open, fill at the open
  (unfavourable, slippage against us); else if the bar reaches the stop
  intrabar, fill at the stop (with configured slippage); else no fill.
* **Stop-Limit** → two-stage. The stop is evaluated first using Stop rules; if
  triggered the limit half is evaluated for this same bar using Limit rules.
  An order whose stop has triggered in a previous bar (`stop_triggered=True`)
  behaves purely as a Limit going forward.

All fills are clamped to `[bar.low, bar.high]` after slippage so the
hypothesis property `fill.low <= fill.price <= fill.high` always holds.
"""

from __future__ import annotations

from collections.abc import Iterable

from tradeview.backtest.slippage import SlippageModel
from tradeview.backtest.types import (
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from tradeview.data.types import Bar

__all__ = ["match_orders", "stop_triggers"]


def match_orders(
    bar: Bar,
    pending: Iterable[Order],
    *,
    slippage: SlippageModel,
    tick_size: float,
) -> list[Fill]:
    """Return fills produced by matching `pending` orders against `bar`."""
    fills: list[Fill] = []
    for order in pending:
        if order.status is not OrderStatus.PENDING:
            continue
        ref = _reference_price(bar, order)
        if ref is None:
            continue
        # Limit-priced orders never fill worse than their limit.
        slipped = ref
        if order.type in (OrderType.MARKET, OrderType.STOP):
            slipped = slippage.apply(ref, order.side, tick_size, bar.volume)
        # Clamp into the bar's range — slippage must never push fills outside.
        clamped = min(max(slipped, bar.low), bar.high)
        fills.append(
            Fill(
                order_id=order.id,
                time=bar.time,
                symbol=bar.symbol,
                side=order.side,
                qty=order.qty,
                price=clamped,
                commission=0.0,  # commission is computed by the broker layer
                slippage=clamped - ref,
            )
        )
    return fills


def stop_triggers(bar: Bar, order: Order) -> bool:
    """True when `bar` triggers a not-yet-triggered stop-limit order."""
    if order.type is not OrderType.STOP_LIMIT or order.stop_triggered:
        return False
    return _stop_fill_price(bar, order.side, order.stop_price) is not None  # type: ignore[arg-type]


def _reference_price(bar: Bar, order: Order) -> float | None:
    """Decide the reference fill price for one order against one bar.

    Returns `None` when the order doesn't fill in this bar. The branching is
    deliberately per-order-type rather than dispatch-table to keep the rule
    book legible alongside `docs/backtest-semantics.md`.
    """
    if order.type is OrderType.MARKET:
        return bar.open

    if order.type is OrderType.LIMIT:
        return _limit_fill_price(bar, order.side, order.limit_price)  # type: ignore[arg-type]

    if order.type is OrderType.STOP:
        return _stop_fill_price(bar, order.side, order.stop_price)  # type: ignore[arg-type]

    # OrderType.STOP_LIMIT (validated at construction; only 4 enum members)
    if order.stop_triggered:
        return _limit_fill_price(bar, order.side, order.limit_price)  # type: ignore[arg-type]

    triggered_at = _stop_fill_price(bar, order.side, order.stop_price)  # type: ignore[arg-type]
    if triggered_at is None:
        return None
    return _limit_fill_with_implicit_open(
        implicit_open=triggered_at,
        high=bar.high,
        low=bar.low,
        side=order.side,
        limit=order.limit_price,  # type: ignore[arg-type]
    )


def _limit_fill_price(bar: Bar, side: OrderSide, limit: float) -> float | None:
    if side is OrderSide.BUY:
        if bar.open <= limit:
            return bar.open  # gap through, favourable
        if bar.low <= limit:
            return limit  # crossed intrabar
        return None
    # SELL
    if bar.open >= limit:
        return bar.open
    if bar.high >= limit:
        return limit
    return None


def _stop_fill_price(bar: Bar, side: OrderSide, stop: float) -> float | None:
    if side is OrderSide.BUY:
        # Buy-stop: trigger when market rises to `stop`.
        if bar.open >= stop:
            return bar.open  # gap up past stop, unfavourable
        if bar.high >= stop:
            return stop  # triggered intrabar
        return None
    # SELL
    # Sell-stop: trigger when market falls to `stop`.
    if bar.open <= stop:
        return bar.open  # gap down past stop, unfavourable
    if bar.low <= stop:
        return stop
    return None


def _limit_fill_with_implicit_open(
    *,
    implicit_open: float,
    high: float,
    low: float,
    side: OrderSide,
    limit: float,
) -> float | None:
    """Like `_limit_fill_price` but with an `implicit_open` overriding `bar.open`.

    Used by the stop-limit two-stage: once the stop triggers at `triggered_at`,
    the remainder of the bar behaves as a limit order whose "open" is
    `triggered_at` instead of `bar.open`.
    """
    if side is OrderSide.BUY:
        if implicit_open <= limit:
            return implicit_open
        if low <= limit:
            return limit
        return None
    if implicit_open >= limit:
        return implicit_open
    if high >= limit:
        return limit
    return None
