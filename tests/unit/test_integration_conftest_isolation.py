"""Regression guard for the integration-test DB-isolation contract.

The integration conftest is the only thing standing between the test
suite's `alembic downgrade base` and the user's production data. If a
future refactor accidentally removes the safety guard, this test
catches it without needing to actually run the integration suite (which
would otherwise be the canary).

The relevant invariants are:

1. The conftest sets ``DB_NAME`` (or its test-suffixed override) before
   importing ``tradeview.config``.
2. The conftest defines an ``_assert_test_db`` function that hard-fails
   when the resolved DB name does not end with ``_test``.

Both are pure-text invariants — the conftest can't be safely imported
in a unit-test context (it has session-level side effects) — so we
just read the source.
"""

from __future__ import annotations

from pathlib import Path

CONFTEST = Path(__file__).resolve().parents[1] / "integration" / "conftest.py"


def test_conftest_overrides_db_name_before_settings_import() -> None:
    """The `DB_NAME = tradeview_test` env-var override must be set
    *before* `from tradeview.config import get_settings` runs — pydantic
    Settings is evaluated at import time, so the order is load-bearing."""
    text = CONFTEST.read_text(encoding="utf-8")
    set_idx = text.find('os.environ["DB_NAME"]')
    import_idx = text.find("from tradeview.config")
    assert set_idx != -1, "DB_NAME override missing"
    assert import_idx != -1, "tradeview.config import missing"
    assert set_idx < import_idx, (
        "DB_NAME override must run BEFORE tradeview.config is imported "
        "(pydantic Settings is evaluated at import time)"
    )


def test_conftest_has_test_db_suffix_assertion() -> None:
    """Belt-and-braces: if a future config bug bypasses the env-var
    override, an assertion at module-import time must hard-fail with
    a message naming the offending DB."""
    text = CONFTEST.read_text(encoding="utf-8")
    assert "_assert_test_db" in text, "safety guard function missing"
    assert "endswith" in text and '"_test"' in text, (
        "guard must check that the DB name ends in '_test'"
    )
    assert "REFUSING TO RUN" in text, (
        "guard must raise a loud, descriptive error so a misconfigured "
        "run can't silently destroy production data"
    )


def test_conftest_creates_test_db_if_missing() -> None:
    """The conftest must self-bootstrap the test DB so the first run on
    a fresh dev environment doesn't fail with 'database does not exist'."""
    text = CONFTEST.read_text(encoding="utf-8")
    assert "_ensure_test_db_exists" in text
    assert "CREATE DATABASE" in text
    # TimescaleDB extension install on the freshly-created DB is required
    # because the migrations call `create_hypertable`.
    assert "CREATE EXTENSION IF NOT EXISTS timescaledb" in text
