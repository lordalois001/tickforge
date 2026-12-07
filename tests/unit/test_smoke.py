"""Smoke test — ensures package imports and CI works."""

import tickforge


def test_version() -> None:
    assert tickforge.__version__ == "0.1.0"
