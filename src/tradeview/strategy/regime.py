"""RegimeDetector — base class stub (Phase 3).

Full detector implementations land in Phase 5d. This module only
provides the shape that:

* Plugin discovery uses to recognise detector classes in `detectors/`.
* The Phase-5d `StrategySwitcher` will consume.
* GUI Configuration Editor will introspect for the regime-vocabulary
  table.

Per CLAUDE.md → Architektur-Invarianten → Symbol-Naming convention:
every detector defines its **own** regime vocabulary as an `Enum`
attribute (`regime_type`). There is no global regime catalogue.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from enum import Enum
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from tradeview.strategy.context import StrategyContext

__all__ = ["RegimeDetector"]


class RegimeDetector(ABC):
    """A detector classifies the current market state into a regime drawn
    from its own enum.

    Required class attributes:

    * `version` — SemVer (same convention as `Strategy`).
    * `regime_type` — the `Enum` subclass whose members are the possible
      classification outputs.

    Optional metadata:

    * `name`, `description`, `author`, `hidden`, `regime_colors`.

    Concrete subclasses implement `classify(ctx) -> regime_type member`.
    The Phase-5d work will add hierarchical optimisation, the
    `StrategySwitcher`, and serialisation into the `configurations`
    table — none of that is in scope here.
    """

    # ─── metadata ────────────────────────────────────────────────────────

    name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    author: ClassVar[str] = ""
    version: ClassVar[str]  # required
    hidden: ClassVar[bool] = False
    regime_type: ClassVar[type[Enum]]  # required
    #: Optional mapping `regime → CSS-style colour string`. Used by the GUI
    #: to tint chart backgrounds during replay / live.
    regime_colors: ClassVar[Mapping[Enum, str]] = {}

    # ─── subclass validation ────────────────────────────────────────────

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        # Skip abstract intermediates — see Strategy.__init_subclass__ for
        # the rationale (ABCMeta sets `__abstractmethods__` after
        # `__init_subclass__` runs).
        for attr_name in dir(cls):
            attr = getattr(cls, attr_name, None)
            if getattr(attr, "__isabstractmethod__", False):
                return

        if not getattr(cls, "version", None):
            raise TypeError(f"{cls.__name__}: class attribute `version` is required")
        regime_type = getattr(cls, "regime_type", None)
        if regime_type is None or not (
            isinstance(regime_type, type) and issubclass(regime_type, Enum)
        ):
            raise TypeError(
                f"{cls.__name__}: class attribute `regime_type` must be an `enum.Enum` subclass"
            )
        if not cls.name:
            cls.name = cls.__name__

    # ─── classification ─────────────────────────────────────────────────

    @abstractmethod
    def classify(self, ctx: StrategyContext) -> Enum:
        """Return the current regime as a member of `self.regime_type`.

        Called by the engine / StrategySwitcher on every bar boundary
        relevant to the detector (concrete signalling in Phase 5d).
        """
