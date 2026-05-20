"""Downsample helpers for chart rendering.

When the visible bar count exceeds the user-configurable threshold
(default 10 000 per `docs/design-system.md`), the chart pane runs the
visible-range slice through one of the helpers here before handing it
to `CandlestickItem`. The goal is "looks the same, draws faster" — we
keep the rendered geometry close to the full-resolution version while
cutting paint cost.

Two strategies:

* `every_nth`: deterministic stride-based decimation. Fast, but loses
  spikes between sampled bars.
* `lttb`: Largest-Triangle-Three-Buckets, the standard "preserve visual
  shape" downsampler. Slower than `every_nth` but keeps the
  high-amplitude bars that matter for traders.

Both functions operate on an "OHLC frame" represented as four numpy
arrays of equal length (open, high, low, close) plus a parallel x
array. They return decimated counterparts.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

__all__ = ["every_nth", "lttb"]


def every_nth(
    x: NDArray[np.float64],
    open_: NDArray[np.float64],
    high: NDArray[np.float64],
    low: NDArray[np.float64],
    close: NDArray[np.float64],
    target: int,
) -> tuple[
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
]:
    """Stride-based decimation to roughly `target` bars.

    Always includes the first and last bar so the visible range
    boundaries don't shift. Returns the input unchanged if it's already
    short enough.
    """
    n = x.shape[0]
    if target <= 0:
        raise ValueError(f"every_nth: target must be > 0, got {target}")
    if n <= target:
        return x, open_, high, low, close
    stride = max(1, n // target)
    idx = np.arange(0, n, stride)
    # Ensure last index is present so the trailing edge of the chart is
    # at the actual final bar, not the last stride boundary.
    if idx[-1] != n - 1:
        idx = np.append(idx, n - 1)
    return x[idx], open_[idx], high[idx], low[idx], close[idx]


def lttb(
    x: NDArray[np.float64],
    open_: NDArray[np.float64],
    high: NDArray[np.float64],
    low: NDArray[np.float64],
    close: NDArray[np.float64],
    target: int,
) -> tuple[
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
]:
    """Largest-Triangle-Three-Buckets on `close` to pick the visually
    important indices, then return the OHLC tuple sliced by them.

    Algorithm (Sveinn Steinarsson, 2013):

    1. Always keep the first and last points.
    2. Split the middle into `target - 2` equal buckets.
    3. For each bucket, pick the point that makes the largest triangle
       with the previously-kept point and the average of the next
       bucket.

    We apply the bucket selection over `close` because that's the
    series traders read off the chart; the kept indices then slice all
    five arrays in unison so the candles drawn at the picked positions
    keep their true OHLC values.
    """
    n = x.shape[0]
    if target <= 2 or target >= n:
        # Either degenerate (need >= 2 endpoints + at least one middle
        # bucket) or no downsampling needed.
        if target >= n:
            return x, open_, high, low, close
        raise ValueError(f"lttb: target must be > 2 and < n ({n}), got {target}")

    bucket_size = (n - 2) / (target - 2)
    selected_indices = [0]
    a = 0
    for i in range(target - 2):
        bucket_start = int(np.floor(i * bucket_size)) + 1
        bucket_end = min(int(np.floor((i + 1) * bucket_size)) + 1, n - 1)
        next_start = bucket_end
        next_end = min(int(np.floor((i + 2) * bucket_size)) + 1, n - 1)
        if next_end <= next_start:
            # Penultimate bucket — average just the final point.
            avg_x = float(x[-1])
            avg_y = float(close[-1])
        else:
            avg_x = float(x[next_start:next_end].mean())
            avg_y = float(close[next_start:next_end].mean())
        # Find the point in the current bucket that maximises the
        # triangle area with (a, avg).
        ax, ay = float(x[a]), float(close[a])
        bucket_slice = slice(bucket_start, bucket_end)
        bx = x[bucket_slice]
        by = close[bucket_slice]
        if bx.size == 0:
            continue
        areas = np.abs((ax - avg_x) * (by - ay) - (ax - bx) * (avg_y - ay))
        pick = int(areas.argmax()) + bucket_start
        selected_indices.append(pick)
        a = pick
    selected_indices.append(n - 1)
    idx = np.array(selected_indices, dtype=np.int64)
    return x[idx], open_[idx], high[idx], low[idx], close[idx]
