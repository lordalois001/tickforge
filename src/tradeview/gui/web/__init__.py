"""Web-side chart assets (HTML / JS / vendored lightweight-charts).

These files are loaded by :class:`tradeview.gui.chart_view.ChartView`
into a ``QWebEngineView``. They are pure static assets — no Python
code lives here — but the directory is a Python package so the assets
can be located via ``importlib.resources`` and the installer picks
them up as part of the wheel.

See ``LICENSE-lightweight-charts.txt`` for the vendored library's
license (Apache 2.0, TradingView Inc.).
"""

from __future__ import annotations
