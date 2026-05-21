"""Replay subsystem — runs a backtest in a worker thread and exposes
the result through a frame-by-frame controller.

Re-exports land here as the components in this package ship; for now
the public symbols are the runner pieces. The controller and indicator
helpers land in subsequent commits.
"""

from __future__ import annotations

from tradeview.gui.replay.runner import BacktestRunner, RunConfig

__all__ = [
    "BacktestRunner",
    "RunConfig",
]
