"""Plugin discovery: scan strategies/ and detectors/ for subclasses.

`Registry.scan(strategies_dir, detectors_dir)` walks the two directories
recursively, dynamic-imports every non-underscore `*.py` file, and
collects every concrete `Strategy` and `RegimeDetector` subclass it
finds.

Discovery rules (per CLAUDE.md and Phase-3 spec):

* Files whose name starts with `_` are ignored (templates,
  intra-development helpers).
* Classes with `hidden = True` are loaded but excluded from the
  discovery result (so they can be present in source without showing
  up in the GUI / CLI).
* A broken file (import error) is logged at WARNING level and the
  rest of the scan continues — one bad strategy must not block
  discovery.
* `watchdog`-based hot-reload is **not** in the default path. The
  `Registry(dev=True)` flag is wired but the actual implementation is
  marked TODO — Phase 3 explicitly ships without it (KISS) so a
  development server doesn't accidentally inherit reload behaviour we
  haven't proven safe yet.

The registry is independent of `IndicatorCache._REGISTRY` (which is
populated at import time by the `@register_indicator` decorator on
built-in indicators). Strategies and detectors are *user* code in a
directory; indicators are *engine* code shipped with the library.
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from tickforge.logging import get_logger
from tickforge.strategy.base import Strategy
from tickforge.strategy.regime import RegimeDetector

__all__ = ["DiscoveryResult", "Registry"]

_log = get_logger(__name__)


@dataclass(slots=True)
class DiscoveryResult:
    strategies: dict[str, type[Strategy]] = field(default_factory=dict)
    detectors: dict[str, type[RegimeDetector]] = field(default_factory=dict)
    errors: list[tuple[Path, str]] = field(default_factory=list)
    """List of `(file_path, traceback_text)` for every broken file. The
    rest of the scan completes despite these — they are reported, not
    fatal."""


class Registry:
    """Plugin discovery facade.

    Construct once per scan target set. Call `scan(...)` to produce a
    `DiscoveryResult`. Re-scanning is allowed; module objects are
    re-imported through `importlib.util.spec_from_file_location` with a
    unique synthetic module name per call to avoid Python's import cache
    serving stale code in a `Registry(dev=True)` setup.
    """

    def __init__(self, *, dev: bool = False) -> None:
        self._dev = dev
        self._counter = 0

    @property
    def dev(self) -> bool:
        return self._dev

    def scan(
        self,
        strategies_dir: Path | str | None = None,
        detectors_dir: Path | str | None = None,
    ) -> DiscoveryResult:
        """Walk the two directories and collect plugins. Either path may
        be `None` to skip that family.
        """
        result = DiscoveryResult()
        if strategies_dir is not None:
            self._walk_into(
                Path(strategies_dir).expanduser().resolve(),
                base_class=Strategy,  # type: ignore[type-abstract]
                bucket=result.strategies,
                errors=result.errors,
            )
        if detectors_dir is not None:
            self._walk_into(
                Path(detectors_dir).expanduser().resolve(),
                base_class=RegimeDetector,  # type: ignore[type-abstract]
                bucket=result.detectors,
                errors=result.errors,
            )
        return result

    # ─── internals ──────────────────────────────────────────────────────

    def _walk_into[T](
        self,
        root: Path,
        *,
        base_class: type[T],
        bucket: dict[str, type[T]],
        errors: list[tuple[Path, str]],
    ) -> None:
        if not root.exists():
            _log.warning("discovery.dir_missing", path=str(root))
            return
        for path in sorted(root.rglob("*.py")):
            if path.name.startswith("_"):
                continue
            if path.name == "__init__.py":
                continue
            try:
                self._import_one(path, base_class=base_class, bucket=bucket)
            except Exception:
                tb = traceback.format_exc()
                errors.append((path, tb))
                _log.warning(
                    "discovery.import_failed",
                    path=str(path),
                    error_first_line=tb.splitlines()[-1] if tb else "",
                )

    def _import_one[T](
        self,
        path: Path,
        *,
        base_class: type[T],
        bucket: dict[str, type[T]],
    ) -> None:
        self._counter += 1
        # Synthetic module name avoids collisions with the package and
        # makes re-scans pick up fresh code instead of cached modules.
        mod_name = f"_tickforge_discovery_{self._counter}_{path.stem}"
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"could not create module spec for {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            # Don't leak the synthetic module name into sys.modules
            # forever — each scan run leaves the namespace clean.
            sys.modules.pop(mod_name, None)
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if isinstance(attr, type) and issubclass(attr, base_class) and attr is not base_class:
                # Skip still-abstract intermediates.
                if getattr(attr, "__abstractmethods__", None):
                    continue
                if getattr(attr, "hidden", False):
                    continue
                # Last-write-wins for duplicate names (intentional — a
                # scan that re-loads strategies replaces the cached entry).
                name = getattr(attr, "name", attr.__name__) or attr.__name__
                bucket[name] = attr
