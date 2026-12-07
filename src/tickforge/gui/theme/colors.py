"""Theme color tokens for TickForge GUI.

Single source of truth. Never use raw hex codes in widgets — always import
from here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Colors:
    # Backgrounds
    bg_primary: str = "#0A0E14"
    bg_secondary: str = "#11161E"
    bg_elevated: str = "#1A222D"
    bg_hover: str = "#1F2A38"
    bg_selected: str = "#1E3A52"

    # Borders
    border_subtle: str = "#1F2A38"
    border_default: str = "#2A3441"
    border_accent: str = "#2A5A7A"

    # Accents
    accent_primary: str = "#4FC3F7"
    accent_bright: str = "#82D9FF"
    accent_muted: str = "#2A5A7A"

    # Text
    text_primary: str = "#E4E8EF"
    text_secondary: str = "#8B97A8"
    text_disabled: str = "#4A5568"
    text_inverse: str = "#0A0E14"

    # Trading-specific
    bullish: str = "#26A69A"
    bearish: str = "#EF5350"
    neutral: str = "#8B97A8"
    warning: str = "#FFA726"
    error: str = "#EF5350"
    success: str = "#66BB6A"


# Singleton instance
colors = Colors()
