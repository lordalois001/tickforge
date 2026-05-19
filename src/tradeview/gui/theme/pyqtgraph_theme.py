"""pyqtgraph theme integration.

pyqtgraph doesn't pick up Qt stylesheets — it needs explicit configuration.
This module applies our theme to pyqtgraph globally.
"""
from __future__ import annotations

import pyqtgraph as pg

from .colors import colors as c


def apply_pyqtgraph_theme() -> None:
    """Apply theme to pyqtgraph globally. Call once at app startup."""
    pg.setConfigOption("background", c.bg_primary)
    pg.setConfigOption("foreground", c.text_primary)
    pg.setConfigOption("antialias", True)
    pg.setConfigOption("useOpenGL", False)  # OpenGL kann unter macOS Probleme machen


def style_plot_widget(plot: pg.PlotWidget) -> None:
    """Apply theme to a single PlotWidget."""
    plot.setBackground(c.bg_primary)
    plot.showGrid(x=True, y=True, alpha=0.12)

    for axis_name in ("bottom", "left", "right", "top"):
        axis = plot.getAxis(axis_name)
        if axis is not None:
            axis.setPen(c.border_subtle)
            axis.setTextPen(c.text_secondary)


# Candle colors for charts
CANDLE_BULL_BODY = c.bullish
CANDLE_BULL_WICK = c.bullish
CANDLE_BEAR_BODY = c.bearish
CANDLE_BEAR_WICK = c.bearish

# Indicator color palette (rotate through these for multiple indicators)
INDICATOR_PALETTE = [
    c.accent_primary,   # main accent
    "#FFD54F",          # yellow
    "#BA68C8",          # purple
    "#FF8A65",          # coral
    "#A5D6A7",          # light green
    "#90A4AE",          # blue gray
]
