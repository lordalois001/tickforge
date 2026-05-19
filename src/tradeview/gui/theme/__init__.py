"""TradeView GUI theme.

Single source of truth for colors, typography, spacing, and styling.
Never use raw hex codes in widgets — always import from here.

Usage:
    from tradeview.gui.theme import colors, fonts, spacing, build_stylesheet

    app.setStyleSheet(build_stylesheet())
    apply_pyqtgraph_theme()
"""

from .colors import colors
from .pyqtgraph_theme import (
    CANDLE_BEAR_BODY,
    CANDLE_BEAR_WICK,
    CANDLE_BULL_BODY,
    CANDLE_BULL_WICK,
    INDICATOR_PALETTE,
    apply_pyqtgraph_theme,
    style_plot_widget,
)
from .spacing import radii, spacing
from .stylesheet import build_stylesheet
from .typography import fonts

__all__ = [
    "CANDLE_BEAR_BODY",
    "CANDLE_BEAR_WICK",
    "CANDLE_BULL_BODY",
    "CANDLE_BULL_WICK",
    "INDICATOR_PALETTE",
    "apply_pyqtgraph_theme",
    "build_stylesheet",
    "colors",
    "fonts",
    "radii",
    "spacing",
    "style_plot_widget",
]
