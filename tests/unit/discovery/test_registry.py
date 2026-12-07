"""Tests for `tickforge.discovery.registry.Registry`.

Synthetic strategy / detector files in `tmp_path`. The registry must:

* find every concrete `Strategy` / `RegimeDetector` subclass,
* skip `_*.py` files,
* skip `hidden = True` classes,
* not crash when one file is broken — just record the error and
  continue with the rest.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

from tickforge.discovery.registry import Registry


def _write(path: Path, text: str) -> None:
    path.write_text(dedent(text).lstrip(), encoding="utf-8")


# ─── happy path ─────────────────────────────────────────────────────────────


def test_finds_concrete_strategy(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    _write(
        sdir / "alpha.py",
        """
        from tickforge.strategy.base import Strategy

        class AlphaStrategy(Strategy):
            version = "0.1.0"
            def on_bar(self, ctx, bar): pass
        """,
    )
    res = Registry().scan(strategies_dir=sdir)
    assert "AlphaStrategy" in res.strategies
    assert res.strategies["AlphaStrategy"].version == "0.1.0"


def test_finds_concrete_detector(tmp_path: Path) -> None:
    ddir = tmp_path / "detectors"
    ddir.mkdir()
    _write(
        ddir / "trend.py",
        """
        from enum import Enum
        from tickforge.strategy.regime import RegimeDetector

        class Regime(Enum):
            UP = "up"
            DOWN = "down"

        class TrendDetector(RegimeDetector):
            version = "0.1.0"
            regime_type = Regime
            def classify(self, ctx): return Regime.UP
        """,
    )
    res = Registry().scan(detectors_dir=ddir)
    assert "TrendDetector" in res.detectors


# ─── filters ───────────────────────────────────────────────────────────────


def test_underscore_prefixed_files_are_skipped(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    _write(
        sdir / "_template.py",
        """
        from tickforge.strategy.base import Strategy
        class TemplateStrategy(Strategy):
            version = "0.1.0"
            def on_bar(self, ctx, bar): pass
        """,
    )
    res = Registry().scan(strategies_dir=sdir)
    assert res.strategies == {}


def test_hidden_classes_are_skipped(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    _write(
        sdir / "two.py",
        """
        from tickforge.strategy.base import Strategy

        class Visible(Strategy):
            version = "0.1.0"
            def on_bar(self, ctx, bar): pass

        class Hidden(Strategy):
            version = "0.1.0"
            hidden = True
            def on_bar(self, ctx, bar): pass
        """,
    )
    res = Registry().scan(strategies_dir=sdir)
    assert "Visible" in res.strategies
    assert "Hidden" not in res.strategies


def test_abstract_intermediates_are_skipped(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    _write(
        sdir / "mixed.py",
        """
        from tickforge.strategy.base import Strategy

        class AbstractBase(Strategy):
            # Inherits abstract on_bar; not a concrete strategy.
            def some_helper(self): return 1

        class Concrete(AbstractBase):
            version = "0.1.0"
            def on_bar(self, ctx, bar): pass
        """,
    )
    res = Registry().scan(strategies_dir=sdir)
    assert "AbstractBase" not in res.strategies
    assert "Concrete" in res.strategies


# ─── error tolerance ──────────────────────────────────────────────────────


def test_broken_file_is_reported_not_fatal(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    _write(sdir / "broken.py", "this is not valid python {{{\n")
    _write(
        sdir / "ok.py",
        """
        from tickforge.strategy.base import Strategy
        class OkStrategy(Strategy):
            version = "0.1.0"
            def on_bar(self, ctx, bar): pass
        """,
    )
    res = Registry().scan(strategies_dir=sdir)
    # Broken file recorded in errors, ok file still discovered.
    assert any("broken.py" in str(p) for p, _ in res.errors)
    assert "OkStrategy" in res.strategies


def test_missing_directory_is_warned_not_fatal(tmp_path: Path) -> None:
    nonexistent = tmp_path / "does_not_exist"
    res = Registry().scan(strategies_dir=nonexistent, detectors_dir=nonexistent)
    assert res.strategies == {}
    assert res.detectors == {}


# ─── recursion / multiple files ───────────────────────────────────────────


def test_recursive_walk_finds_nested_files(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    (sdir / "deep" / "deeper").mkdir(parents=True)
    _write(
        sdir / "deep" / "deeper" / "nested.py",
        """
        from tickforge.strategy.base import Strategy
        class DeepStrategy(Strategy):
            version = "0.1.0"
            def on_bar(self, ctx, bar): pass
        """,
    )
    res = Registry().scan(strategies_dir=sdir)
    assert "DeepStrategy" in res.strategies


def test_dev_flag_is_stored(tmp_path: Path) -> None:
    r = Registry(dev=True)
    assert r.dev is True
    # The hot-reload watchdog is a TODO; constructing with dev=True must not
    # crash, but no behaviour beyond storage is asserted yet.


def test_rescan_picks_up_changes(tmp_path: Path) -> None:
    sdir = tmp_path / "strategies"
    sdir.mkdir()
    target = sdir / "evolving.py"
    _write(
        target,
        """
        from tickforge.strategy.base import Strategy
        class EvolvingStrategy(Strategy):
            version = "0.1.0"
            description = "first"
            def on_bar(self, ctx, bar): pass
        """,
    )
    reg = Registry()
    res1 = reg.scan(strategies_dir=sdir)
    assert res1.strategies["EvolvingStrategy"].description == "first"

    _write(
        target,
        """
        from tickforge.strategy.base import Strategy
        class EvolvingStrategy(Strategy):
            version = "0.2.0"
            description = "second"
            def on_bar(self, ctx, bar): pass
        """,
    )
    res2 = reg.scan(strategies_dir=sdir)
    assert res2.strategies["EvolvingStrategy"].description == "second"
    assert res2.strategies["EvolvingStrategy"].version == "0.2.0"
