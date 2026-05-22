"""Tests for `tradeview.config` Settings module."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from tradeview.config import (
    DatabaseSettings,
    Environment,
    LogLevel,
    MT5Settings,
    ProjectXSettings,
    Settings,
    get_settings,
)


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    """Avoid leaking cached Settings between tests."""
    get_settings.cache_clear()


def test_database_url_is_asyncpg_flavoured() -> None:
    db = DatabaseSettings(
        host="db.example.com",
        port=5555,
        name="mydb",
        user="alice",
        password=SecretStr("s3cret"),
    )
    assert db.url == "postgresql+asyncpg://alice:s3cret@db.example.com:5555/mydb"
    assert db.sync_url == "postgresql+psycopg://alice:s3cret@db.example.com:5555/mydb"
    assert db.dsn == "postgresql://alice:s3cret@db.example.com:5555/mydb"


def test_database_defaults_match_docker_compose_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # CI / shell may have DB_* set — clear them so we observe the in-code defaults.
    for name in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    db = DatabaseSettings(_env_file=None)  # type: ignore[call-arg]
    assert db.host == "localhost"
    assert db.port == 5432
    assert db.name == "tradeview"
    assert db.user == "tradeview"
    assert db.password.get_secret_value() == "changeme"


def test_database_reads_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_HOST", "envhost")
    monkeypatch.setenv("DB_PORT", "6543")
    monkeypatch.setenv("DB_NAME", "envdb")
    monkeypatch.setenv("DB_USER", "envuser")
    monkeypatch.setenv("DB_PASSWORD", "envpass")
    db = DatabaseSettings(_env_file=None)  # type: ignore[call-arg]
    assert db.host == "envhost"
    assert db.port == 6543
    assert db.name == "envdb"
    assert db.user == "envuser"
    assert db.password.get_secret_value() == "envpass"


def test_projectx_configured_flag() -> None:
    empty = ProjectXSettings(_env_file=None)  # type: ignore[call-arg]
    assert empty.configured is False

    filled = ProjectXSettings(username="bob", api_key=SecretStr("k"))
    assert filled.configured is True


def test_mt5_configured_flag() -> None:
    empty = MT5Settings(_env_file=None)  # type: ignore[call-arg]
    assert empty.configured is False

    filled = MT5Settings(login="1", password=SecretStr("p"), server="srv")
    assert filled.configured is True


def test_settings_env_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.env is Environment.TEST
    assert s.log_level is LogLevel.DEBUG
    assert s.is_test is True
    assert s.is_production is False


def test_settings_is_production() -> None:
    s = Settings(env=Environment.PRODUCTION)
    assert s.is_production is True
    assert s.is_test is False


def test_get_settings_is_cached() -> None:
    a = get_settings()
    b = get_settings()
    assert a is b


def test_password_does_not_leak_in_repr() -> None:
    db = DatabaseSettings(password=SecretStr("supersecret"))
    assert "supersecret" not in repr(db)


def test_optuna_dir_default_is_under_tradeview_home() -> None:
    """Plan adjustment: per-run Optuna SQLite files live under
    ``~/.tradeview/optuna/`` so multiple parallel studies are
    addressable and the dashboard subprocess can find them."""
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.optuna_dir.name == "optuna"
    assert s.optuna_dir.parent.name == ".tradeview"
