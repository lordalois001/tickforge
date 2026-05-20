"""Backtest domain types — Order, Fill, Position, Trade.

Per CLAUDE.md → Architektur-Invarianten:
* Frozen + slots dataclasses (no validation overhead on hot paths).
* `None` means "unknown". No magic zero substitution.

Per `docs/backtest-semantics.md`:
* Netting only: a `Position` carries a signed net `qty`, never parallel long
  and short positions on the same symbol.
* Trade P&L is computed off the fill prices and the symbol's `point_value`
  (`tick_value / tick_size`). The accounting equation
  `equity = cash + unrealized` is enforced at the broker layer; this module
  just provides the building blocks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

__all__ = [
    "Fill",
    "Order",
    "OrderSide",
    "OrderStatus",
    "OrderType",
    "Position",
    "Trade",
]


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is OrderSide.BUY else -1


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OrderStatus(StrEnum):
    PENDING = "pending"
    INACTIVE = "inactive"  # bracket children before the parent fills
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class Order:
    """An order in the pending queue. Immutable; the broker tracks status
    transitions by emitting new `Order` instances or by lookup tables."""

    id: int
    time: datetime
    symbol: str
    side: OrderSide
    qty: int
    type: OrderType
    limit_price: float | None = None
    stop_price: float | None = None
    status: OrderStatus = OrderStatus.PENDING
    # Bracket linkage. `parent_id` is set on SL/TP children; `linked_oco_id`
    # points to the sibling so a fill on one cancels the other.
    parent_id: int | None = None
    linked_oco_id: int | None = None
    # Stop-limit two-stage flag: True after the stop has triggered, then the
    # limit half is in play.
    stop_triggered: bool = False

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"qty must be > 0, got {self.qty}")
        if self.type is OrderType.LIMIT and self.limit_price is None:
            raise ValueError("limit_price required for LIMIT orders")
        if self.type is OrderType.STOP and self.stop_price is None:
            raise ValueError("stop_price required for STOP orders")
        if self.type is OrderType.STOP_LIMIT and (
            self.limit_price is None or self.stop_price is None
        ):
            raise ValueError("stop_limit orders require both stop_price and limit_price")


@dataclass(frozen=True, slots=True)
class Fill:
    """One execution. The broker may produce multiple fills per order in
    future phases (partial fills); for Phase 2 each order produces exactly
    one fill at the matched price."""

    order_id: int
    time: datetime
    symbol: str
    side: OrderSide
    qty: int
    price: float
    commission: float
    slippage: float
    """Slippage applied to the reference price, in price units (not ticks).

    Stored for analytics; the `price` field is already the post-slippage
    fill price.
    """

    @property
    def side_sign(self) -> int:
        return self.side.sign

    @property
    def signed_qty(self) -> int:
        return self.qty * self.side.sign


@dataclass(frozen=True, slots=True)
class Position:
    """Netted position on one symbol. `qty > 0` is long, `qty < 0` is short,
    `qty == 0` is flat (and `avg_entry_price` is undefined in that case;
    callers should use `is_flat`).
    """

    symbol: str
    qty: int = 0
    avg_entry_price: float = 0.0

    def is_flat(self) -> bool:
        return self.qty == 0

    def is_long(self) -> bool:
        return self.qty > 0

    def is_short(self) -> bool:
        return self.qty < 0

    def unrealized_pnl(self, current_price: float, point_value: float) -> float:
        if self.qty == 0:
            return 0.0
        return (current_price - self.avg_entry_price) * self.qty * point_value


@dataclass(frozen=True, slots=True)
class Trade:
    """A round-trip: one entry fill matched with one exit fill that fully
    closed the position. For partial closes we'd produce multiple `Trade`
    records, one per closed quantum — that's a Phase-3 concern. In Phase 2
    every exit closes the entire position.
    """

    entry: Fill
    exit: Fill
    qty: int
    point_value: float
    realized_pnl: float = field(init=False)

    def __post_init__(self) -> None:
        sign = self.entry.side_sign  # +1 if entry was BUY, -1 if SELL
        gross = (self.exit.price - self.entry.price) * sign * self.qty * self.point_value
        object.__setattr__(self, "realized_pnl", gross)

    @property
    def gross_pnl(self) -> float:
        return self.realized_pnl

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.entry.commission - self.exit.commission

    @property
    def is_winner(self) -> bool:
        return self.gross_pnl > 0

    @property
    def duration_seconds(self) -> float:
        return (self.exit.time - self.entry.time).total_seconds()

    @property
    def side(self) -> OrderSide:
        return self.entry.side
