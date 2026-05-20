"""Tests for the `RegimeDetector` ABC stub.

Full detector implementations come in Phase 5d. This file pins the
metadata-validation contract that plugin discovery and the eventual
`StrategySwitcher` will rely on.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, ClassVar

import pytest

from tradeview.strategy.regime import RegimeDetector

if TYPE_CHECKING:
    from tradeview.strategy.context import StrategyContext


class _Regime(Enum):
    UP = "up"
    DOWN = "down"
    RANGE = "range"


class _OK(RegimeDetector):
    version = "0.1.0"
    regime_type = _Regime

    def classify(self, ctx: StrategyContext) -> _Regime:
        return _Regime.RANGE


def test_concrete_detector_constructs() -> None:
    d = _OK()
    assert d.version == "0.1.0"
    assert d.regime_type is _Regime
    assert d.classify(None) is _Regime.RANGE  # type: ignore[arg-type]


def test_name_defaults_to_class_name() -> None:
    assert _OK.name == "_OK"


def test_missing_version_raises() -> None:
    with pytest.raises(TypeError, match="version"):

        class _Bad(RegimeDetector):
            regime_type = _Regime

            def classify(self, ctx: StrategyContext) -> _Regime:
                return _Regime.UP


def test_missing_regime_type_raises() -> None:
    with pytest.raises(TypeError, match="regime_type"):

        class _Bad(RegimeDetector):
            version = "0.1.0"

            def classify(self, ctx: StrategyContext) -> _Regime:
                return _Regime.UP


def test_regime_type_must_be_enum_subclass() -> None:
    with pytest.raises(TypeError, match="enum"):

        class _Bad(RegimeDetector):
            version = "0.1.0"
            regime_type = str  # not an Enum subclass

            def classify(self, ctx: StrategyContext) -> object:
                return "x"


def test_subclass_must_implement_classify() -> None:
    class _MissingClassify(RegimeDetector):
        version = "0.1.0"
        regime_type = _Regime

    with pytest.raises(TypeError):
        _MissingClassify()  # type: ignore[abstract]


def test_abstract_intermediate_skips_metadata_validation() -> None:
    class _AbstractBase(RegimeDetector):
        """No `classify` -> still abstract -> validation skipped."""

    assert _AbstractBase.__abstractmethods__  # type: ignore[attr-defined]


def test_hidden_flag_defaults_false() -> None:
    assert _OK.hidden is False


def test_hidden_flag_can_be_true() -> None:
    class _Hidden(RegimeDetector):
        version = "0.1.0"
        regime_type = _Regime
        hidden = True

        def classify(self, ctx: StrategyContext) -> _Regime:
            return _Regime.UP

    assert _Hidden.hidden is True


def test_regime_colors_defaults_empty() -> None:
    assert dict(_OK.regime_colors) == {}


def test_regime_colors_can_be_provided() -> None:
    class _Coloured(RegimeDetector):
        version = "0.1.0"
        regime_type = _Regime
        regime_colors: ClassVar[dict[_Regime, str]] = {
            _Regime.UP: "#0f0",
            _Regime.DOWN: "#f00",
            _Regime.RANGE: "#888",
        }

        def classify(self, ctx: StrategyContext) -> _Regime:
            return _Regime.RANGE

    assert _Coloured.regime_colors[_Regime.UP] == "#0f0"
