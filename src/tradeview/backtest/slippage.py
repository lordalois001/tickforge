"""Slippage models.

Per `docs/backtest-semantics.md`: slippage is applied to the *reference* fill
price (the open, the limit, or the stop) in the direction unfavourable to the
trade. A buy gets a higher fill, a sell gets a lower fill — never the other
way around (the `test_slippage_never_helps_the_trader_*` invariant tests).

Two implementations:

* `FixedTickSlippage(ticks)` — `ticks * tick_size` added or subtracted.
* `VolumeProportionalSlippage(base_ticks, scale_per_unit)` — base ticks plus a
  scale factor times the bar volume. When `bar_volume is None` (Dukascopy), we
  fall back to the base-only path so the matcher doesn't break on volume-free
  sources.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from tradeview.backtest.types import OrderSide

__all__ = ["FixedTickSlippage", "SlippageModel", "VolumeProportionalSlippage"]


@runtime_checkable
class SlippageModel(Protocol):
    """Adjusts a reference fill price for slippage.

    Implementations must never improve the trader's price: a BUY's returned
    price is `>= reference_price`, a SELL's is `<= reference_price`.
    """

    def apply(
        self,
        reference_price: float,
        side: OrderSide,
        tick_size: float,
        bar_volume: float | None,
    ) -> float: ...


@dataclass(frozen=True, slots=True)
class FixedTickSlippage:
    """Adds a constant number of ticks, in the direction against the trader."""

    ticks: int

    def __post_init__(self) -> None:
        if self.ticks < 0:
            raise ValueError(f"ticks must be >= 0, got {self.ticks}")

    def apply(
        self,
        reference_price: float,
        side: OrderSide,
        tick_size: float,
        bar_volume: float | None,
    ) -> float:
        delta = self.ticks * tick_size
        return reference_price + delta * side.sign


@dataclass(frozen=True, slots=True)
class VolumeProportionalSlippage:
    """Slippage scales with bar volume.

    `total_ticks = base_ticks + scale_per_unit * bar_volume` when volume is
    known, else `base_ticks` (no information ⇒ no extra). Same direction rules
    as `FixedTickSlippage`.
    """

    base_ticks: int
    scale_per_unit: float

    def __post_init__(self) -> None:
        if self.base_ticks < 0:
            raise ValueError(f"base_ticks must be >= 0, got {self.base_ticks}")
        if self.scale_per_unit < 0:
            raise ValueError(f"scale_per_unit must be >= 0, got {self.scale_per_unit}")

    def apply(
        self,
        reference_price: float,
        side: OrderSide,
        tick_size: float,
        bar_volume: float | None,
    ) -> float:
        if bar_volume is None or bar_volume <= 0:
            total_ticks: float = float(self.base_ticks)
        else:
            total_ticks = self.base_ticks + self.scale_per_unit * bar_volume
        delta = total_ticks * tick_size
        return reference_price + delta * side.sign
