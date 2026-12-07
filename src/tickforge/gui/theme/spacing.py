"""Theme spacing, radii, and shadow tokens."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Spacing:
    # Phase-4-UI bumped every step by ~1.4x for more breathing room
    # in the dense main window. Old values are preserved here as
    # comments so future tweaks can see the original baseline.
    xs: int = 6  # was 4
    sm: int = 11  # was 8
    md: int = 16  # was 12
    lg: int = 22  # was 16
    xl: int = 32  # was 24
    xxl: int = 44  # was 32


@dataclass(frozen=True)
class Radii:
    sm: int = 2
    md: int = 4
    lg: int = 6


spacing = Spacing()
radii = Radii()
