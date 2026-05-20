"""Built-in indicator package.

Importing this package triggers `@register_indicator` decorators on every
built-in indicator class, populating the registry consulted by
`tradeview.indicators.base.IndicatorCache.get`. Strategies obtain
indicators by name via `ctx.indicator("sma", period=20)` — they do not
need to import these modules directly.
"""

from __future__ import annotations

from tradeview.indicators import (
    moving_averages,  # noqa: F401  — registers SMA / EMA / WMA
    oscillators,  # noqa: F401      — registers RSI / MACD
    trend,  # noqa: F401             — registers Stochastic / ADX
    volatility,  # noqa: F401        — registers BollingerBands / ATR
    volume,  # noqa: F401            — registers VWAP / OBV
)
