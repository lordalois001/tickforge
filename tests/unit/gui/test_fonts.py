"""Tests for `tradeview.gui.fonts`.

Three cases:

* All expected files present → `ok=True`, `missing` empty.
* Some files present, some missing → `ok=False`, `missing` lists the
  absent ones, the loaded files still register with Qt.
* Directory missing entirely → `ok=False`, every expected file appears
  in `missing`, no crash.

We monkey-patch `FONT_DIR` rather than mucking with the real
`assets/fonts/` directory because the developer's machine may or may
not have the bundled files locally.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from tradeview.gui import fonts as fonts_mod


@pytest.fixture
def stub_font_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the loader at an isolated directory we own."""
    monkeypatch.setattr(fonts_mod, "FONT_DIR", tmp_path)
    return tmp_path


def _real_font_bytes() -> bytes | None:
    """Read an arbitrary on-disk font so the test isn't synthesizing
    a broken TTF that Qt rejects. None if no bundled font is locally
    available (then the happy-path test is skipped)."""
    candidate = fonts_mod._repo_root() / "assets" / "fonts" / "Inter-Regular.ttf"
    if not candidate.exists():
        return None
    return candidate.read_bytes()


def test_loader_happy_path(stub_font_dir: Path, qapp: QApplication) -> None:
    real = _real_font_bytes()
    if real is None:
        pytest.skip("Bundled fonts not installed locally; run ./scripts/download_fonts.sh")
    # Put a real-but-renamed TTF where each expected file should be.
    for name in fonts_mod.EXPECTED_FILES:
        (stub_font_dir / name).write_bytes(real)

    result = fonts_mod.load_bundled_fonts()
    assert result.ok
    assert result.missing == []
    assert set(result.loaded) == set(fonts_mod.EXPECTED_FILES)


def test_loader_partial_missing(
    stub_font_dir: Path, qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    real = _real_font_bytes()
    if real is None:
        pytest.skip("Bundled fonts not installed locally")
    present = fonts_mod.EXPECTED_FILES[:2]
    for name in present:
        (stub_font_dir / name).write_bytes(real)

    result = fonts_mod.load_bundled_fonts()
    assert not result.ok
    assert set(result.loaded) == set(present)
    assert set(result.missing) == set(fonts_mod.EXPECTED_FILES) - set(present)


def test_loader_dir_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The font dir itself doesn't exist — every expected file is
    flagged missing, the loader doesn't raise. Qt isn't even touched
    (no QApplication required), so the test is fully isolated."""
    monkeypatch.setattr(fonts_mod, "FONT_DIR", tmp_path / "does_not_exist")
    result = fonts_mod.load_bundled_fonts()
    assert not result.ok
    assert set(result.missing) == set(fonts_mod.EXPECTED_FILES)
    assert result.loaded == []
