"""Central configuration via pydantic-settings.

Loads from environment variables and `.env`. Exposes one `Settings` instance
that the rest of the codebase imports from here. Never read env vars directly.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class DatabaseSettings(BaseSettings):
    """TimescaleDB / PostgreSQL connection."""

    model_config = SettingsConfigDict(
        env_prefix="DB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "localhost"
    port: int = 5432
    name: str = "tickforge"
    user: str = "tickforge"
    password: SecretStr = SecretStr("changeme")

    @computed_field(repr=False)  # type: ignore[prop-decorator]
    @property
    def url(self) -> str:
        """SQLAlchemy URL using asyncpg driver."""
        return (
            f"postgresql+asyncpg://{self.user}:{self.password.get_secret_value()}"
            f"@{self.host}:{self.port}/{self.name}"
        )

    @computed_field(repr=False)  # type: ignore[prop-decorator]
    @property
    def sync_url(self) -> str:
        """SQLAlchemy URL using psycopg (sync). Used by Alembic offline mode."""
        return (
            f"postgresql+psycopg://{self.user}:{self.password.get_secret_value()}"
            f"@{self.host}:{self.port}/{self.name}"
        )

    @computed_field(repr=False)  # type: ignore[prop-decorator]
    @property
    def dsn(self) -> str:
        """Raw libpq DSN for asyncpg/psycopg directly."""
        return (
            f"postgresql://{self.user}:{self.password.get_secret_value()}"
            f"@{self.host}:{self.port}/{self.name}"
        )


class ProjectXSettings(BaseSettings):
    """ProjectX / TopstepX futures broker credentials."""

    model_config = SettingsConfigDict(
        env_prefix="PROJECT_X_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    username: str = ""
    api_key: SecretStr = SecretStr("")
    api_url: str = "https://api.topstepx.com"
    ws_url: str = "wss://rtc.topstepx.com/hubs/market"

    @property
    def configured(self) -> bool:
        """True if credentials look populated (rough heuristic, no live check)."""
        return bool(self.username) and bool(self.api_key.get_secret_value())


class MT5Settings(BaseSettings):
    """MetaTrader 5 bridge — Windows-only or via remote bridge."""

    model_config = SettingsConfigDict(
        env_prefix="MT5_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bridge_url: str = "http://localhost:8765"
    login: str = ""
    password: SecretStr = SecretStr("")
    server: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.login) and bool(self.password.get_secret_value()) and bool(self.server)


class Settings(BaseSettings):
    """Top-level application settings.

    Access via `from tickforge.config import settings` (cached instance).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    env: Environment = Field(default=Environment.DEVELOPMENT, alias="ENV")
    log_level: LogLevel = Field(default=LogLevel.INFO, alias="LOG_LEVEL")

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    project_x: ProjectXSettings = Field(default_factory=ProjectXSettings)
    mt5: MT5Settings = Field(default_factory=MT5Settings)

    data_dir: Path = Field(default=Path("data"))
    models_dir: Path = Field(default=Path("models"))
    user_plugins_dir: Path = Field(default=Path.home() / ".tickforge")
    optuna_dir: Path = Field(default=Path.home() / ".tickforge" / "optuna")
    """Directory for persistent Optuna study SQLite files.

    The Optimizer GUI writes one DB per run when "Persist Optuna study"
    is checked, so the optuna-dashboard subprocess can serve it. Layout:
    ``<optuna_dir>/<strategy>_<symbol>_<timeframe>_<timestamp>.db``.
    Multiple parallel studies are addressable; cleanup is by hand.
    """

    @property
    def is_production(self) -> bool:
        return self.env == Environment.PRODUCTION

    @property
    def is_test(self) -> bool:
        return self.env == Environment.TEST


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached Settings instance.

    Use `get_settings.cache_clear()` in tests to force a reload after monkeypatching env.
    """
    return Settings()


__all__ = [
    "DatabaseSettings",
    "Environment",
    "LogLevel",
    "MT5Settings",
    "ProjectXSettings",
    "Settings",
    "get_settings",
]


# Type-safe overrides for static analysis. `Literal` re-exports keep mypy happy
# if callers want to constrain the env name.
EnvName = Literal["development", "test", "production"]
