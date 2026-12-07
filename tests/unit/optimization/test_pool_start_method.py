"""The optimizer pool must never fork its multi-threaded parent."""

from __future__ import annotations

from tickforge.optimization.pool_runner import _pool


def test_pool_workers_are_spawned() -> None:
    # No task is submitted, so no worker process is started.
    with _pool(n_workers=1, bars_path="", symbol_info={}, plugin_dir="") as pool:
        assert pool._mp_context.get_start_method() == "spawn"  # type: ignore[attr-defined]
