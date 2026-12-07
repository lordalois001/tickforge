"""Theme typography tokens."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FontSpec:
    family: str
    size_px: int
    weight: int  # 400 normal, 500 medium, 600 semibold


@dataclass(frozen=True)
class Fonts:
    # UI fonts (Inter)
    display: FontSpec = FontSpec("Inter", 24, 600)
    heading: FontSpec = FontSpec("Inter", 16, 600)
    subheading: FontSpec = FontSpec("Inter", 14, 500)
    body: FontSpec = FontSpec("Inter", 13, 400)
    label: FontSpec = FontSpec("Inter", 11, 500)

    # Monospace fonts (JetBrains Mono)
    mono_lg: FontSpec = FontSpec("JetBrains Mono", 14, 500)
    mono: FontSpec = FontSpec("JetBrains Mono", 12, 400)
    mono_sm: FontSpec = FontSpec("JetBrains Mono", 11, 400)


fonts = Fonts()
