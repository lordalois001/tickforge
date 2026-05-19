"""Theme spacing, radii, and shadow tokens."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Spacing:
    xs: int = 4
    sm: int = 8
    md: int = 12
    lg: int = 16
    xl: int = 24
    xxl: int = 32


@dataclass(frozen=True)
class Radii:
    sm: int = 2
    md: int = 4
    lg: int = 6


spacing = Spacing()
radii = Radii()
