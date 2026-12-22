"""Конфигурация приложения."""
import os
from dataclasses import dataclass, field


def _secure_cookie() -> bool | None:
    raw = os.getenv("MEDARCHIVE_COOKIE_SECURE")
    if raw is None:
        return None
    value = raw.strip().lower()
    if value not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
        raise ValueError("Invalid MEDARCHIVE_COOKIE_SECURE")
    return value in {"1", "true", "yes", "on"}


@dataclass
class Config:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "MEDARCHIVE_DATABASE_URL",
            "postgresql+asyncpg://medarchive:medarchive@localhost:5432/medarchive",
        )
    )
    postgres_enabled: bool = field(
        default_factory=lambda: os.environ.get("MEDARCHIVE_POSTGRES_ENABLED", "true").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    auth_backend: str = field(
        default_factory=lambda: os.environ.get("MEDARCHIVE_AUTH_BACKEND", "postgresql").strip().lower()
    )
    environment: str = field(
        default_factory=lambda: os.environ.get("MEDARCHIVE_ENVIRONMENT", "development").strip().lower()
    )
    cookie_secure: bool | None = field(default_factory=_secure_cookie)
    secret_key: str | None = field(
        default_factory=lambda: os.environ.get("MEDARCHIVE_SECRET_KEY")
    )

    transport: str = field(default_factory=lambda: os.getenv("MEDARCHIVE_TRANSPORT", "https"))

    def __post_init__(self) -> None:
        if self.transport not in {"https", "http"}:
            raise ValueError("MEDARCHIVE_TRANSPORT must be https or http")
        if self.transport == "http" and self.environment != "production":
            raise ValueError("MEDARCHIVE_TRANSPORT=http requires the production profile")
        if self.environment != "production" and self.cookie_secure is None:
            self.cookie_secure = False
        if self.auth_backend != "postgresql":
            raise ValueError("MEDARCHIVE_AUTH_BACKEND must be postgresql; SQLite is retired")
        if self.environment not in {"development", "test", "production"}:
            raise ValueError("MEDARCHIVE_ENVIRONMENT must be development, test or production")
        if self.auth_backend == "postgresql" and not self.postgres_enabled:
            raise ValueError(
                "MEDARCHIVE_POSTGRES_ENABLED=true is required for PostgreSQL authentication"
            )
        if self.auth_backend == "postgresql":
            self.effective_database_url
        if self.environment == "production" and self.auth_backend == "postgresql":
            if self.cookie_secure is not (self.transport == "https"):
                raise ValueError(
                    "MEDARCHIVE_COOKIE_SECURE must explicitly match MEDARCHIVE_TRANSPORT"
                )
            if self.secret_key is None or len(self.secret_key.strip()) < 32:
                raise ValueError(
                    "MEDARCHIVE_SECRET_KEY must contain at least 32 characters for PostgreSQL production authentication"
                )

    @property
    def effective_database_url(self) -> str:
        if not self.database_url.startswith("postgresql+asyncpg://"):
            raise RuntimeError(
                "MEDARCHIVE_DATABASE_URL must use postgresql+asyncpg://"
            )
        return self.database_url

    @property
    def effective_secret_key(self) -> str:
        if self.secret_key is None:
            raise RuntimeError(
                "MEDARCHIVE_SECRET_KEY not set — "
                "generate with: python -c 'import secrets; print(secrets.token_urlsafe(32))'"
            )
        return self.secret_key
