"""Bundled-font loader for the TradeView GUI.

The fonts are pulled by `scripts/download_fonts.sh` into
`assets/fonts/` and are git-ignored — see `assets/fonts/README.md`.
`load_bundled_fonts(app)` registers every present `.ttf` with Qt's
font database. Files missing? The app still launches; we just emit a
`fonts.bundled.missing` warning and the system default sans/mono are
used per the typography fallback chain defined in the theme.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QFontDatabase

from tradeview.logging import get_logger

__all__ = ["FONT_DIR", "FontLoadResult", "load_bundled_fonts"]

_log = get_logger(__name__)


def _repo_root() -> Path:
    """Walk up from this file until we find the repo root (marker:
    `pyproject.toml`). Falls back to four-levels-up which is correct for
    the installed-from-source layout, and acceptable for a wheel install
    too (the fonts won't be there in that case, which the missing-files
    path already handles gracefully)."""
    here = Path(__file__).resolve()
    for parent in (here, *here.parents):
        if (parent / "pyproject.toml").exists():
            return parent
    return here.parents[3]


FONT_DIR: Path = _repo_root() / "assets" / "fonts"

# Files we expect after `download_fonts.sh`. Listed explicitly so the
# warning message tells the user exactly what's missing instead of just
# "no fonts found".
EXPECTED_FILES: tuple[str, ...] = (
    "Inter-Regular.ttf",
    "Inter-Medium.ttf",
    "Inter-SemiBold.ttf",
    "JetBrainsMono-Regular.ttf",
    "JetBrainsMono-Medium.ttf",
)


class FontLoadResult:
    """Outcome of `load_bundled_fonts`. Lightweight on purpose — callers
    typically only care about `ok` and `missing` for the log line."""

    __slots__ = ("loaded", "missing", "ok")

    def __init__(self, loaded: list[str], missing: list[str]) -> None:
        self.loaded = loaded
        self.missing = missing
        self.ok = not missing

    def __repr__(self) -> str:  # pragma: no cover — debug only
        return f"FontLoadResult(loaded={self.loaded!r}, missing={self.missing!r})"


def load_bundled_fonts() -> FontLoadResult:
    """Register the bundled fonts with Qt. Idempotent — Qt's font
    database dedups by file content, so re-loading is harmless.

    Returns a `FontLoadResult` with the file names that were loaded and
    the ones that were missing. The caller (`gui.app.bootstrap`) reads
    `ok` to decide whether to warn the user.
    """
    loaded: list[str] = []
    missing: list[str] = []
    if not FONT_DIR.exists():
        _log.warning(
            "fonts.bundled.dir_missing",
            font_dir=str(FONT_DIR),
            hint="Run ./scripts/download_fonts.sh",
        )
        return FontLoadResult(loaded=[], missing=list(EXPECTED_FILES))

    for filename in EXPECTED_FILES:
        path = FONT_DIR / filename
        if not path.exists():
            missing.append(filename)
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id == -1:
            # File was there but Qt couldn't parse it. Treat as missing
            # so the caller's warning is accurate.
            missing.append(filename)
            _log.warning("fonts.bundled.load_failed", path=str(path))
            continue
        loaded.append(filename)

    if missing:
        _log.warning(
            "fonts.bundled.missing",
            missing=missing,
            font_dir=str(FONT_DIR),
            hint="Run ./scripts/download_fonts.sh",
        )
    else:
        _log.info("fonts.bundled.loaded", count=len(loaded))
    return FontLoadResult(loaded=loaded, missing=missing)
