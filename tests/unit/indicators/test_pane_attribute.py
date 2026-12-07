"""Every registered indicator must declare which chart pane it belongs in.

Phase-5 introduces ``Indicator.PANE`` so the replay UI can route each
indicator to either the price chart (`"main"`) or a separate sub-pane
(`"sub"`). The check is here, not in ``Indicator.__init_subclass__``,
because the base class itself ships a usable default and we want a
deliberate test on the *set* of registered indicators rather than a
fail-on-import.
"""

from __future__ import annotations

import pytest

from tickforge.indicators.base import _REGISTRY, IndicatorPane

# Indicators denominated in price overlay the main chart; everything
# else goes to the sub-pane. The mapping is the contract; if a new
# indicator changes its kind, update this dict and the failure will
# point straight to it.
_EXPECTED_PANES: dict[str, IndicatorPane] = {
    "sma": "main",
    "ema": "main",
    "wma": "main",
    "bollinger": "main",
    "vwap": "main",
    "rsi": "sub",
    "macd": "sub",
    "atr": "sub",
    "stochastic": "sub",
    "adx": "sub",
    "obv": "sub",
}


def test_registry_is_non_empty() -> None:
    assert _REGISTRY, "indicator registry is empty — built-ins not imported"


@pytest.mark.parametrize("name", sorted(_REGISTRY))
def test_indicator_declares_valid_pane(name: str) -> None:
    cls = _REGISTRY[name]
    assert cls.PANE in ("main", "sub"), (
        f"{cls.__name__}.PANE = {cls.PANE!r}, must be 'main' or 'sub'"
    )


@pytest.mark.parametrize("name,expected", sorted(_EXPECTED_PANES.items()))
def test_indicator_pane_matches_expected(name: str, expected: IndicatorPane) -> None:
    assert name in _REGISTRY, f"{name} not registered"
    assert expected == _REGISTRY[name].PANE, (
        f"{name}: expected PANE={expected!r}, got {_REGISTRY[name].PANE!r}"
    )


def test_every_registered_indicator_has_expected_entry() -> None:
    """Catch new indicators that someone added without classifying them."""
    missing = set(_REGISTRY) - set(_EXPECTED_PANES)
    assert not missing, (
        f"new indicators registered without a pane assignment in this test: "
        f"{sorted(missing)}. Add them to _EXPECTED_PANES."
    )
