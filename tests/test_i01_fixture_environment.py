"""Verify isolated PostgreSQL configuration restores environment after failures."""
import os

import pytest
from medarchive.config import Config


@pytest.mark.parametrize("exceptional", [False, True])
def test_fixture_restores_environment(monkeypatch, exceptional):
    monkeypatch.setenv("MEDARCHIVE_DATABASE_URL", "postgresql+asyncpg://test:test@localhost/previous")
    monkeypatch.setenv("MEDARCHIVE_SECRET_KEY", "previous-test-secret")
    def configure():
        with monkeypatch.context() as env:
            env.setenv("MEDARCHIVE_DATABASE_URL", "postgresql+asyncpg://test:test@localhost/isolated")
            env.setenv("MEDARCHIVE_SECRET_KEY", "isolated-test-secret")
            env.setenv("MEDARCHIVE_AUTH_BACKEND", "postgresql")
            env.setenv("MEDARCHIVE_POSTGRES_ENABLED", "true")
            env.setenv("MEDARCHIVE_ENVIRONMENT", "test")
            cfg = Config()
            assert cfg.effective_database_url.endswith("/isolated")
            assert cfg.effective_secret_key == "isolated-test-secret"
            if exceptional:
                raise RuntimeError("synthetic failure")
    if exceptional:
        with pytest.raises(RuntimeError, match="synthetic failure"):
            configure()
    else:
        configure()
    assert os.environ["MEDARCHIVE_DATABASE_URL"].endswith("/previous")
    assert os.environ["MEDARCHIVE_SECRET_KEY"] == "previous-test-secret"
