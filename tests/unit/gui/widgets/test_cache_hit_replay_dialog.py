"""Tests for `CacheHitReplayDialog`.

Modal dialogs are awkward to test under pytest-qt because `exec()`
blocks. We avoid that by exercising the three buttons through their
slot handlers directly -- the buttons themselves carry no logic, the
state lives in ``_choice``.
"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from tickforge.gui.widgets.cache_hit_replay_dialog import (
    CacheHitChoice,
    CacheHitReplayDialog,
)


def test_initial_choice_is_cancelled(qapp: QApplication) -> None:
    """Dialog must start in CANCELLED so a synchronous read before
    ``exec()`` doesn't fire a spurious action."""
    dlg = CacheHitReplayDialog(backtest_run_id=42, trial_number=7)
    assert dlg.choice() is CacheHitChoice.CANCELLED


def test_open_button_sets_open_original(qapp: QApplication) -> None:
    dlg = CacheHitReplayDialog(backtest_run_id=42, trial_number=7)
    dlg._on_open()
    assert dlg.choice() is CacheHitChoice.OPEN_ORIGINAL


def test_rerun_button_sets_re_run_trial(qapp: QApplication) -> None:
    dlg = CacheHitReplayDialog(backtest_run_id=42, trial_number=7)
    dlg._on_rerun()
    assert dlg.choice() is CacheHitChoice.RE_RUN_TRIAL


def test_message_contains_backtest_run_id_and_trial_number(qapp: QApplication) -> None:
    """The message must surface BOTH the trial_number (so the user
    knows which row they clicked) and the backtest_run_id (so they
    can correlate with the original run's history)."""
    dlg = CacheHitReplayDialog(backtest_run_id=42, trial_number=7)
    from PySide6.QtWidgets import QLabel  # noqa: PLC0415 — test-only local import

    labels = dlg.findChildren(QLabel)
    label_text = " ".join(lbl.text() for lbl in labels)
    assert "42" in label_text
    assert "7" in label_text
