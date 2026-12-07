"""Smoke tests for the `_template.py` files shipped under
`strategies/` and `detectors/`.

The templates are not auto-discovered (leading underscore), but copying
one as the starting point for a new strategy or detector is the
documented onboarding path. If the template doesn't even import, every
new contributor hits a confusing first-mile error.

These tests load both files via `importlib` (as discovery would, if it
weren't skipping them) and assert:

  * The module loads — no ImportError, no syntax error.
  * `Strategy.__init_subclass__` validation passes on the example
    subclass — so the version / timeframes / warmup_bars contract is
    satisfied.
  * The example subclass is concrete (no abstract methods left).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from tickforge.data.types import Timeframe
from tickforge.strategy.base import Strategy
from tickforge.strategy.regime import RegimeDetector

REPO_ROOT = Path(__file__).resolve().parents[3]
STRATEGIES_TEMPLATE = REPO_ROOT / "strategies" / "_template.py"
DETECTORS_TEMPLATE = REPO_ROOT / "detectors" / "_template.py"


def _load(path: Path, synthetic_name: str) -> object:
    spec = importlib.util.spec_from_file_location(synthetic_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[synthetic_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(synthetic_name, None)
    return module


def test_strategies_template_imports_and_validates() -> None:
    assert STRATEGIES_TEMPLATE.exists(), "strategies/_template.py is missing"
    module = _load(STRATEGIES_TEMPLATE, "_tickforge_test_strategies_template")
    cls = module.MyStrategy  # type: ignore[attr-defined]
    assert issubclass(cls, Strategy)
    assert not cls.__abstractmethods__, (
        f"Template strategy still has abstract methods: {cls.__abstractmethods__}"
    )
    assert cls.version, "Template strategy must declare a `version`"
    assert cls.timeframes, "Template strategy must declare `timeframes`"
    # Catch Phase-2-era string timeframes leaking back in (must be `Timeframe` enum).
    for tf in cls.timeframes:
        assert isinstance(tf, Timeframe), (
            f"Template strategy timeframe {tf!r} must be a Timeframe enum, not a string"
        )
    # Param discovery should find every declared Param descriptor.
    params = cls.parameters()
    assert set(params.keys()) >= {"period", "threshold", "direction"}


def test_detectors_template_imports_and_validates() -> None:
    assert DETECTORS_TEMPLATE.exists(), "detectors/_template.py is missing"
    module = _load(DETECTORS_TEMPLATE, "_tickforge_test_detectors_template")
    cls = module.MyDetector  # type: ignore[attr-defined]
    assert issubclass(cls, RegimeDetector)
    assert cls.version, "Template detector must declare a `version`"
    assert cls.regime_type is module.MyRegime  # type: ignore[attr-defined]
