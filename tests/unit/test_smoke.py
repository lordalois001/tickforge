"""Smoke test — ensures package imports and CI works."""

import tradeview


def test_version() -> None:
    assert tradeview.__version__ == "0.1.0"
