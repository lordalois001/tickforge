"""The repository is public: market data must never be tracked."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_DATA_SUFFIXES = frozenset(
    {
        ".csv",
        ".tsv",
        ".parquet",
        ".feather",
        ".arrow",
        ".h5",
        ".hdf5",
        ".bi5",
        ".dbn",
        ".zst",
        ".zip",
        ".gz",
        ".7z",
        ".db",
        ".duckdb",
        ".sqlite",
        ".sqlite3",
        ".dump",
        ".pkl",
        ".npy",
        ".npz",
        ".xlsx",
        ".jsonl",
    }
)
# Lock files are large by nature; the chart library is vendored code.
_LARGE_OK = frozenset(
    {"uv.lock", "src/tickforge/gui/web/lightweight-charts.standalone.production.js"}
)
_MAX_BYTES = 300_000


def _tracked_files() -> list[str]:
    git = shutil.which("git")
    if git is None or not (_ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    out = subprocess.run(
        [git, "ls-files", "-z"], cwd=_ROOT, capture_output=True, text=True, check=True
    ).stdout
    return [name for name in out.split("\0") if name]


def test_no_data_files_are_tracked() -> None:
    offenders = [f for f in _tracked_files() if Path(f).suffix.lower() in _DATA_SUFFIXES]

    assert offenders == []


def test_no_unexpectedly_large_files_are_tracked() -> None:
    offenders = [
        f
        for f in _tracked_files()
        if f not in _LARGE_OK and (_ROOT / f).is_file() and (_ROOT / f).stat().st_size > _MAX_BYTES
    ]

    assert offenders == []
