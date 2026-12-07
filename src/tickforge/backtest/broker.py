"""Simulated broker — state machine on top of pure matching.

Owns the truth about cash, positions, pending orders, and the closed-trade
ledger. The engine drives it by:

1. Asking `match_orders(...)` for fills against the current bar.
2. Calling `apply_fill(fill)` for each.
3. Reading `pending_orders` to know what's still live.
4. Reading `equity(mark)` and `trades` for accounting and metrics.

Per `docs/backtest-semantics.md` → "Cash, P&L, and equity": there is exactly
**one** path for accounting. Realized P&L is added into `cash` on every
close; equity is always `cash + unrealized(mark)`. Never double-count by
adding `sum(realized)` separately. The property test
`test_property_equity_equals_initial_plus_realized_minus_commission_plus_unrealized`
exists specifically to catch a drift in this invariant.

Per `docs/backtest-semantics.md` → "Bracket orders": children are inactive
until the parent fills. Children are linked OCO; one fill cancels the other.
Cancelling the parent cancels its children regardless of state.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from tickforge.backtest.commission import CommissionModel, PerContract
from tickforge.backtest.types import (
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    Trade,
)

__all__ = ["SimulatedBroker"]


class SimulatedBroker:
    """Single-symbol broker simulation (Phase 2)."""

    def __init__(
        self,
        *,
        symbol: str,
        point_value: float,
        tick_size: float,
        initial_cash: float = 100_000.0,
        commission: CommissionModel | None = None,
    ) -> None:
        self._symbol = symbol
        self._point_value = point_value
        self._tick_size = tick_size
        self._initial_cash = initial_cash
        self._cash = initial_cash
        self._position = Position(symbol=symbol)
        self._commission: CommissionModel = commission or PerContract(rate=0.0)

        # Order tracking: every order ever placed lives in _orders; status
        # encodes lifecycle. Bracket children sit at status=INACTIVE until
        # the parent fills, then flip to PENDING.
        #
        # `_pending_ids` is the O(1) index of orders the matcher actually
        # cares about. Every status flip (INACTIVE↔PENDING, PENDING→FILLED,
        # PENDING→CANCELLED, INACTIVE→CANCELLED) goes through `_set_status`
        # so the index stays in lock-step with `_orders[*].status`.
        self._orders: dict[int, Order] = {}
        self._pending_ids: set[int] = set()
        self._next_id = 1

        # Trade ledger.
        self._trades: list[Trade] = []

        # The fill that opened (or last fully re-opened) the current position.
        # Used to build a `Trade` on close. None when flat.
        self._open_entry_fill: Fill | None = None
        # Aggregate commission paid across all opening fills for the currently
        # open position. We attribute this proportionally to the Trade's entry
        # on (partial or full) close so `Trade.net_pnl` includes the entry
        # commission share. Reset on full close.
        self._open_entry_commission: float = 0.0
        self._open_entry_qty: int = 0

    # ─── exposed state ──────────────────────────────────────────────────

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def point_value(self) -> float:
        return self._point_value

    @property
    def tick_size(self) -> float:
        return self._tick_size

    @property
    def cash(self) -> float:
        return self._cash

    @property
    def position(self) -> Position:
        return self._position

    @property
    def trades(self) -> list[Trade]:
        return list(self._trades)

    @property
    def pending_orders(self) -> list[Order]:
        """Orders currently eligible for matching (status == PENDING).

        O(P) lookup via the `_pending_ids` set — does NOT scan the full
        order ledger. INACTIVE bracket children, CANCELLED, FILLED orders
        are not here — use `all_orders()` to see the full ledger.
        """
        return [self._orders[oid] for oid in self._pending_ids]

    @property
    def commission_model(self) -> CommissionModel:
        return self._commission

    def all_orders(self) -> list[Order]:
        return list(self._orders.values())

    def get_order(self, order_id: int) -> Order | None:
        return self._orders.get(order_id)

    # ─── order placement ────────────────────────────────────────────────

    def place_order(
        self,
        *,
        time: datetime,
        side: OrderSide,
        qty: int,
        type_: OrderType,
        limit_price: float | None = None,
        stop_price: float | None = None,
        parent_id: int | None = None,
        linked_oco_id: int | None = None,
        activate_immediately: bool = True,
    ) -> int:
        """Add an order. Returns the assigned order id.

        `activate_immediately=False` creates the order at status=INACTIVE so
        it sits out of the matcher's view until the broker promotes it
        (typically when a bracket parent fills).
        """
        oid = self._next_id
        self._next_id += 1
        status = OrderStatus.PENDING if activate_immediately else OrderStatus.INACTIVE
        order = Order(
            id=oid,
            time=time,
            symbol=self._symbol,
            side=side,
            qty=qty,
            type=type_,
            limit_price=limit_price,
            stop_price=stop_price,
            status=status,
            parent_id=parent_id,
            linked_oco_id=linked_oco_id,
        )
        self._orders[oid] = order
        if status is OrderStatus.PENDING:
            self._pending_ids.add(oid)
        return oid

    def submit_bracket(
        self,
        *,
        time: datetime,
        side: OrderSide,
        qty: int,
        entry_type: OrderType,
        entry_price: float | None = None,
        stop_price: float,
        target_price: float,
    ) -> int:
        """Submit an atomic entry+SL+TP bracket. Returns the parent order id.

        Per the semantics doc: only the entry is pending immediately. SL and
        TP are inactive until the entry fills, at which point they activate
        and are linked OCO.
        """
        # Validate Limit / Stop / Stop-limit entries have their reference price.
        if entry_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and entry_price is None:
            raise ValueError(f"entry_price required for {entry_type.value} bracket entry")
        if entry_type is OrderType.STOP and entry_price is None:
            raise ValueError("entry_price required for stop bracket entry")

        # Map entry_price to the right field for the chosen order type.
        entry_limit = entry_price if entry_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) else None
        entry_stop = entry_price if entry_type in (OrderType.STOP, OrderType.STOP_LIMIT) else None

        parent_id = self.place_order(
            time=time,
            side=side,
            qty=qty,
            type_=entry_type,
            limit_price=entry_limit,
            stop_price=entry_stop,
        )

        # Children flip side relative to the entry (exit orders).
        exit_side = OrderSide.SELL if side is OrderSide.BUY else OrderSide.BUY

        sl_id = self.place_order(
            time=time,
            side=exit_side,
            qty=qty,
            type_=OrderType.STOP,
            stop_price=stop_price,
            parent_id=parent_id,
            activate_immediately=False,
        )
        tp_id = self.place_order(
            time=time,
            side=exit_side,
            qty=qty,
            type_=OrderType.LIMIT,
            limit_price=target_price,
            parent_id=parent_id,
            activate_immediately=False,
        )
        # Link OCO.
        self._orders[sl_id] = _with_oco(self._orders[sl_id], tp_id)
        self._orders[tp_id] = _with_oco(self._orders[tp_id], sl_id)
        return parent_id

    def mark_stop_triggered(self, order_id: int) -> None:
        """A stop-limit whose stop was hit works as a plain limit from now on."""
        self._orders[order_id] = replace(self._orders[order_id], stop_triggered=True)

    def cancel(self, order_id: int) -> None:
        if order_id not in self._orders:
            raise KeyError(f"unknown order id {order_id}")
        self._mark_cancelled(order_id)
        # Cascade to children — both inactive and active.
        for child_id in self._all_child_ids(order_id):
            self._mark_cancelled(child_id)

    # ─── bracket-child modification (Phase 5c Part 2) ──────────────────────

    def modify_bracket_child(
        self,
        parent_id: int,
        *,
        time: datetime,
        new_stop: float | None = None,
        new_limit: float | None = None,
    ) -> tuple[int, str, float, float]:
        """Modify SL (`new_stop`) or TP (`new_limit`) of the bracket child
        belonging to `parent_id`. Exactly one of `new_stop` / `new_limit` must
        be set.

        Returns ``(child_id, kind, old_price, new_price)`` where ``kind`` is
        ``"sl"`` (STOP child) or ``"tp"`` (LIMIT child).

        Look-ahead safety: the modified child's ``time`` is set to the
        caller-supplied ``time`` (typically ``ctx.now`` at callback-time),
        so the existing matcher-eligibility check ``order.time <= s1_bar.time``
        excludes it from this 1s-bar's match step and lets the *next* 1s-bar
        match against the new price. There is no in-place rewind of a fill
        that already happened earlier in the loop.

        Raises:
            KeyError: if ``parent_id`` doesn't exist.
            ValueError: if both / neither of ``new_stop`` / ``new_limit`` set,
                if the parent has no matching bracket child, or if the
                targeted child is already FILLED / CANCELLED.
        """
        if (new_stop is None) == (new_limit is None):
            raise ValueError(
                "modify_bracket_child: exactly one of new_stop / new_limit must be set"
            )
        if parent_id not in self._orders:
            raise KeyError(f"unknown parent order id {parent_id}")

        want_type = OrderType.STOP if new_stop is not None else OrderType.LIMIT
        kind = "sl" if new_stop is not None else "tp"
        child_id = self._find_bracket_child(parent_id, want_type)
        if child_id is None:
            raise ValueError(
                f"modify_bracket_child: parent {parent_id} has no {kind.upper()} "
                f"child (no {want_type.value} order with parent_id={parent_id})"
            )

        child = self._orders[child_id]
        if child.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED):
            raise ValueError(
                f"modify_bracket_child: child {child_id} is {child.status.value}, "
                "cannot modify a terminal-state order"
            )

        if new_stop is not None:
            assert child.stop_price is not None
            old_price = child.stop_price
            new_price = new_stop
            self._orders[child_id] = _with_prices_and_time(
                child, time=time, stop_price=new_stop, limit_price=child.limit_price
            )
        else:
            assert new_limit is not None
            assert child.limit_price is not None
            old_price = child.limit_price
            new_price = new_limit
            self._orders[child_id] = _with_prices_and_time(
                child, time=time, stop_price=child.stop_price, limit_price=new_limit
            )
        return child_id, kind, old_price, new_price

    def _find_bracket_child(self, parent_id: int, child_type: OrderType) -> int | None:
        for oid, order in self._orders.items():
            if order.parent_id == parent_id and order.type is child_type:
                return oid
        return None

    # ─── fill application ──────────────────────────────────────────────

    def apply_fill(self, fill: Fill) -> Trade | None:
        """Apply a fill to cash and position. Returns a `Trade` when this fill
        reduces or closes a position, else `None` (pure open / grow)."""
        # Always book commission. (The fill carries its own commission value;
        # the engine pre-computes it from the broker's model.)
        self._cash -= fill.commission

        # Mark the source order as FILLED if known.
        order = self._orders.get(fill.order_id)
        if order is not None and order.status is OrderStatus.PENDING:
            self._set_status(fill.order_id, OrderStatus.FILLED)
            # Activate bracket children: any INACTIVE order whose parent_id
            # is this one flips to PENDING. Scan-snapshot first to avoid
            # mutating a dict we'd otherwise be iterating.
            #
            # NOTE: scanning `_orders` here is O(K) per parent fill, where
            # K = total orders ever placed. For non-bracket strategies this
            # finds nothing every time but still walks the list — a
            # secondary O(N*T) hotspot documented in
            # `docs/phase-2-validation.md`. Phase-3 fix candidate: maintain
            # a `parent_id -> list[child_id]` index.
            children_to_activate = [
                child_id
                for child_id, child in self._orders.items()
                if child.parent_id == fill.order_id and child.status is OrderStatus.INACTIVE
            ]
            for child_id in children_to_activate:
                self._set_status(child_id, OrderStatus.PENDING)
            # OCO sibling cancellation.
            if order.linked_oco_id is not None:
                self._mark_cancelled(order.linked_oco_id)

        previous_qty = self._position.qty
        trade = self._update_position(fill)
        self._resize_brackets(previous_qty)
        return trade

    def _resize_brackets(self, previous_qty: int) -> None:
        """Keep live SL/TP orders no larger than the position they protect.

        Runs when a fill reduces, flattens or reverses the position. Orders
        on the wrong side are cancelled. The remaining size goes to the
        newest bracket first, so the oldest one is trimmed first.
        """
        new_qty = self._position.qty
        grew = previous_qty * new_qty > 0 and abs(new_qty) >= abs(previous_qty)
        if previous_qty == 0 or grew:
            return
        brackets: dict[int, list[int]] = {}
        for oid in self._pending_ids:
            parent_id = self._orders[oid].parent_id
            if parent_id is not None:
                brackets.setdefault(parent_id, []).append(oid)
        unprotected = abs(new_qty)
        for parent_id in sorted(brackets, reverse=True):
            size = 0
            for oid in brackets[parent_id]:
                order = self._orders[oid]
                qty = min(order.qty, unprotected)
                if qty == 0 or order.side.sign * new_qty > 0:
                    self._mark_cancelled(oid)
                    continue
                self._orders[oid] = replace(order, qty=qty)
                size = max(size, qty)
            unprotected -= size

    def equity(self, *, mark_price: float) -> float:
        """`cash + unrealized(mark_price)`. Never add Σ(realized) on top —
        realized is already in cash."""
        return self._cash + self._position.unrealized_pnl(mark_price, self._point_value)

    # ─── internals ──────────────────────────────────────────────────────

    def _update_position(self, fill: Fill) -> Trade | None:
        pos = self._position
        incoming = fill.signed_qty
        current = pos.qty

        # Case 1: opening from flat.
        if current == 0:
            self._position = Position(
                symbol=self._symbol,
                qty=incoming,
                avg_entry_price=fill.price,
            )
            self._open_entry_fill = fill
            self._open_entry_commission = fill.commission
            self._open_entry_qty = abs(incoming)
            return None

        # Case 2: same direction — grow position, weighted-average entry.
        if (current > 0 and incoming > 0) or (current < 0 and incoming < 0):
            new_qty = current + incoming
            new_avg = (pos.avg_entry_price * abs(current) + fill.price * abs(incoming)) / abs(
                new_qty
            )
            self._position = Position(
                symbol=self._symbol,
                qty=new_qty,
                avg_entry_price=new_avg,
            )
            self._open_entry_commission += fill.commission
            self._open_entry_qty += abs(incoming)
            # _open_entry_fill stays — the "anchor" of the position is the
            # first fill that opened it.
            return None

        # Case 3: opposite direction — close (partial or full) and maybe flip.
        closing_qty = min(abs(current), abs(incoming))
        direction_sign = 1 if current > 0 else -1
        realized = (
            (fill.price - pos.avg_entry_price) * closing_qty * self._point_value * direction_sign
        )
        self._cash += realized

        assert self._open_entry_fill is not None
        # The Trade's notional entry price is the position's avg_entry_price
        # at the moment of close — this is what the cash math actually used.
        # For a single-fill open this equals the original fill price; for a
        # grown position it's the WAC. Without this synthesis Trade.gross_pnl
        # would drift from the cash-side `realized` for partial closes.
        #
        # Entry commission attribution: proportional to the share of the
        # currently open position being closed. For single-entry single-exit
        # (the Phase-2 common case) this equals the full original commission.
        attributed_commission = (
            self._open_entry_commission * closing_qty / self._open_entry_qty
            if self._open_entry_qty > 0
            else 0.0
        )
        entry_snapshot = Fill(
            order_id=self._open_entry_fill.order_id,
            time=self._open_entry_fill.time,
            symbol=self._open_entry_fill.symbol,
            side=self._open_entry_fill.side,
            qty=closing_qty,
            price=pos.avg_entry_price,
            commission=attributed_commission,
            slippage=0.0,
        )
        # A reversing fill pays one commission for both legs: split it by qty.
        exit_commission = fill.commission * closing_qty / abs(incoming)
        trade = Trade(
            entry=entry_snapshot,
            exit=replace(fill, commission=exit_commission),
            qty=closing_qty,
            point_value=self._point_value,
        )
        self._trades.append(trade)

        remaining = current + incoming

        if remaining == 0:
            # Fully closed.
            self._position = Position(symbol=self._symbol)
            self._open_entry_fill = None
            self._open_entry_commission = 0.0
            self._open_entry_qty = 0
            return trade

        if (remaining > 0) != (current > 0):
            # Flipped: leftover opens a new position in the opposite direction
            # at the fill price. The fill's commission was paid above (in
            # cash); we attribute it to the NEW position so its eventual
            # close picks it up.
            self._position = Position(
                symbol=self._symbol,
                qty=remaining,
                avg_entry_price=fill.price,
            )
            self._open_entry_fill = fill
            self._open_entry_commission = fill.commission - exit_commission
            self._open_entry_qty = abs(remaining)
            return trade

        # Partial close — same direction remains. The open entry trackers
        # shrink by the closed portion (both qty and proportional commission).
        self._open_entry_commission -= attributed_commission
        self._open_entry_qty -= closing_qty
        self._position = Position(
            symbol=self._symbol,
            qty=remaining,
            avg_entry_price=pos.avg_entry_price,
        )
        return trade

    def _mark_cancelled(self, order_id: int) -> None:
        order = self._orders.get(order_id)
        if order is None:
            return
        if order.status is OrderStatus.FILLED:
            return  # already done, no-op
        self._set_status(order_id, OrderStatus.CANCELLED)

    def _set_status(self, order_id: int, new_status: OrderStatus) -> None:
        """Atomic status change. Keeps `_pending_ids` in lock-step.

        Every transition the broker performs goes through here so the
        invariant `oid in _pending_ids  ⇔  _orders[oid].status is PENDING`
        is impossible to break locally.
        """
        order = self._orders[order_id]
        self._orders[order_id] = _with_status(order, new_status)
        if new_status is OrderStatus.PENDING:
            self._pending_ids.add(order_id)
        else:
            self._pending_ids.discard(order_id)

    def _all_child_ids(self, parent_id: int) -> list[int]:
        return [oid for oid, o in self._orders.items() if o.parent_id == parent_id]


def _with_status(order: Order, status: OrderStatus) -> Order:
    """Return a copy of `order` with the new status (frozen-friendly)."""
    return Order(
        id=order.id,
        time=order.time,
        symbol=order.symbol,
        side=order.side,
        qty=order.qty,
        type=order.type,
        limit_price=order.limit_price,
        stop_price=order.stop_price,
        status=status,
        parent_id=order.parent_id,
        linked_oco_id=order.linked_oco_id,
        stop_triggered=order.stop_triggered,
    )


def _with_prices_and_time(
    order: Order,
    *,
    time: datetime,
    stop_price: float | None,
    limit_price: float | None,
) -> Order:
    """Return a copy of `order` with new stop/limit prices and a refreshed
    `time` field (used by `modify_bracket_child` to enforce look-ahead
    safety through the existing matcher-eligibility filter)."""
    return Order(
        id=order.id,
        time=time,
        symbol=order.symbol,
        side=order.side,
        qty=order.qty,
        type=order.type,
        limit_price=limit_price,
        stop_price=stop_price,
        status=order.status,
        parent_id=order.parent_id,
        linked_oco_id=order.linked_oco_id,
        stop_triggered=order.stop_triggered,
    )


def _with_oco(order: Order, oco_id: int) -> Order:
    return Order(
        id=order.id,
        time=order.time,
        symbol=order.symbol,
        side=order.side,
        qty=order.qty,
        type=order.type,
        limit_price=order.limit_price,
        stop_price=order.stop_price,
        status=order.status,
        parent_id=order.parent_id,
        linked_oco_id=oco_id,
        stop_triggered=order.stop_triggered,
    )
