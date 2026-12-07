"""Commission models.

Per `docs/backtest-semantics.md`: commission is deducted from cash separately
from the fill price, so the clean fill price stays in the `Fill` record for
per-trade P&L analytics.

Three implementations cover the common cost structures:

* `PerContract(rate)` — `rate * qty`. Typical for futures brokers.
* `PerTrade(rate)` — flat `rate` per fill, qty-independent. Typical for retail
  equity brokers with a base fee.
* `PercentOfNotional(rate)` — `rate * fill_price * qty * point_value`.
  Typical for FX / crypto.

All return non-negative amounts (asserted by an invariant test).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from tickforge.backtest.types import OrderSide

__all__ = ["CommissionModel", "PerContract", "PerTrade", "PercentOfNotional"]


@runtime_checkable
class CommissionModel(Protocol):
    """Returns the commission charged for one fill, in cash units."""

    def charge(
        self,
        side: OrderSide,
        qty: int,
        fill_price: float,
        point_value: float,
    ) -> float: ...


@dataclass(frozen=True, slots=True)
class PerContract:
    rate: float

    def __post_init__(self) -> None:
        if self.rate < 0:
            raise ValueError(f"rate must be >= 0, got {self.rate}")

    def charge(
        self,
        side: OrderSide,
        qty: int,
        fill_price: float,
        point_value: float,
    ) -> float:
        return self.rate * qty


@dataclass(frozen=True, slots=True)
class PerTrade:
    rate: float

    def __post_init__(self) -> None:
        if self.rate < 0:
            raise ValueError(f"rate must be >= 0, got {self.rate}")

    def charge(
        self,
        side: OrderSide,
        qty: int,
        fill_price: float,
        point_value: float,
    ) -> float:
        return self.rate


@dataclass(frozen=True, slots=True)
class PercentOfNotional:
    rate: float
    """Commission as a fraction of notional: `rate * fill_price * qty * point_value`.

    `rate=0.001` means 10 basis points (0.1%). Use small numbers — `rate=1` is
    100% of notional, which is rarely what you want.
    """

    def __post_init__(self) -> None:
        if self.rate < 0:
            raise ValueError(f"rate must be >= 0, got {self.rate}")

    def charge(
        self,
        side: OrderSide,
        qty: int,
        fill_price: float,
        point_value: float,
    ) -> float:
        return self.rate * fill_price * qty * point_value
