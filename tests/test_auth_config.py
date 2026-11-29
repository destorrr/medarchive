import pytest

from medarchive.config import Config


def test_postgresql_is_default_authentication_backend():
    config = Config(secret_key="test-secret")
    assert config.auth_backend == "postgresql"
    assert config.cookie_secure is False


def test_postgresql_auth_requires_postgresql_adapter():
    with pytest.raises(ValueError, match="MEDARCHIVE_POSTGRES_ENABLED"):
        Config(auth_backend="postgresql", postgres_enabled=False, secret_key="test-secret")


def test_postgresql_auth_can_be_selected_explicitly():
    config = Config(
        postgres_enabled=True,
        auth_backend="postgresql",
        secret_key="test-secret-key-with-at-least-32-characters",
        cookie_secure=True,
        environment="production",
    )
    assert config.auth_backend == "postgresql"
    assert config.cookie_secure is True


def test_unknown_authentication_backend_is_rejected():
    with pytest.raises(ValueError, match="MEDARCHIVE_AUTH_BACKEND"):
        Config(auth_backend="mysql", secret_key="test-secret")


def test_postgresql_auth_rejects_insecure_session_cookie():
    with pytest.raises(ValueError, match="MEDARCHIVE_COOKIE_SECURE"):
        Config(
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="test-secret-key-with-at-least-32-characters",
            environment="production",
        )


def test_postgresql_auth_rejects_short_session_secret():
    with pytest.raises(ValueError, match="MEDARCHIVE_SECRET_KEY"):
        Config(
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="short",
            cookie_secure=True,
            environment="production",
        )

def test_postgresql_auth_allows_non_production_test_configuration():
    config = Config(
        postgres_enabled=True,
        auth_backend="postgresql",
        secret_key="integration-test-secret",
        environment="test",
    )
    assert config.cookie_secure is False


def test_unknown_environment_is_rejected():
    with pytest.raises(ValueError, match="MEDARCHIVE_ENVIRONMENT"):
        Config(environment="staging")


@pytest.mark.parametrize("environment", ["development", "production"])
def test_sqlite_rejected_outside_isolated_tests(environment):
    with pytest.raises(ValueError, match="SQLite is retired"):
        Config(auth_backend="sqlite", environment=environment, postgres_enabled=False)


def test_legacy_regression_configuration_requires_explicit_test_environment():
    config = Config(auth_backend="sqlite", postgres_enabled=False, environment="test")
    assert config.auth_backend == "sqlite"


def test_invalid_postgresql_url_fails_at_configuration():
    with pytest.raises(RuntimeError, match="postgresql"):
        Config(database_url="sqlite:///medarchive.db")


def test_default_application_has_no_sqlite_adapter_or_legacy_routes():
    from medarchive.main import create_app
    import medarchive.dependencies as deps
    app = create_app(Config(secret_key="test-secret"))
    assert deps._db is None
    assert app.state.config.auth_backend == "postgresql"
    endpoints = [getattr(route,"endpoint",None) for route in app.routes]
    assert not any(getattr(fn,"__module__","") in {
        "medarchive.routers.archive","medarchive.routers.packing",
        "medarchive.routers.transfer","medarchive.routers.admin",
        "medarchive.routers.dashboard",
    } for fn in endpoints)



def test_postgresql_application_imports_without_sqlite_driver():
    import subprocess
    import sys
    code = """
import sys
sys.modules['aiosqlite'] = None
from medarchive.config import Config
from medarchive.main import create_app
app = create_app(Config(auth_backend='postgresql', postgres_enabled=True,
                        environment='test', secret_key='isolated-import-test'))
assert not any(name.startswith('medarchive.adapters.sqlite') for name in sys.modules)
assert not any(name in sys.modules for name in (
    'medarchive.routers.archive', 'medarchive.routers.packing',
    'medarchive.routers.transfer', 'medarchive.routers.admin',
    'medarchive.routers.dashboard'))
assert app.state.config.auth_backend == 'postgresql'
"""
    subprocess.run([sys.executable, "-c", code], check=True)
