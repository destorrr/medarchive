import pytest
from medarchive.config import Config


def test_defaults(monkeypatch):
    for key in ("MEDARCHIVE_AUTH_BACKEND", "MEDARCHIVE_POSTGRES_ENABLED",
                "MEDARCHIVE_SECRET_KEY", "MEDARCHIVE_ENVIRONMENT"):
        monkeypatch.delenv(key, raising=False)
    cfg = Config()
    assert cfg.auth_backend == "postgresql"
    assert cfg.postgres_enabled
    assert cfg.secret_key is None
    assert cfg.effective_database_url.startswith("postgresql+asyncpg://")


def test_from_env(monkeypatch):
    monkeypatch.setenv("MEDARCHIVE_DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")
    monkeypatch.setenv("MEDARCHIVE_SECRET_KEY", "test-secret-42")
    cfg = Config()
    assert cfg.secret_key == "test-secret-42"
    assert cfg.effective_database_url == "postgresql+asyncpg://test:test@localhost/test"
