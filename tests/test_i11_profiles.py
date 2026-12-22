import secrets
from uuid import uuid4

import httpx
import pytest

from medarchive.config import Config
from medarchive.main import create_app


@pytest.mark.parametrize("transport,secure", [
    ("http", "true"), ("http", "disabled"), ("http", ""), ("http", None),
    ("https", "false"), ("https", None), ("", "false"), ("ftp", "true"),
])
def test_bad_production_profile(monkeypatch, transport, secure):
    monkeypatch.setenv("MEDARCHIVE_TRANSPORT", transport)
    if secure is None:
        monkeypatch.delenv("MEDARCHIVE_COOKIE_SECURE", raising=False)
    else:
        monkeypatch.setenv("MEDARCHIVE_COOKIE_SECURE", secure)
    with pytest.raises(ValueError):
        Config(environment="production", secret_key="x"*32)


@pytest.mark.parametrize("secure", [True, False])
def test_profile_requires_secret_and_runtime(secure):
    profile = dict(environment="production", cookie_secure=secure, transport="https" if secure else "http")
    with pytest.raises(ValueError, match="SECRET_KEY"):
        Config(**profile, secret_key="short")
    with pytest.raises(ValueError, match="medarchive_runtime"):
        create_app(Config(**profile, secret_key="x"*32,
                          database_url="postgresql+asyncpg://medarchive_backup:test@localhost/lab"))


async def profile_check(runtime, password, secure):
    protocol = "https" if secure else "http"
    config = Config(database_url=runtime, environment="production", secret_key=secrets.token_hex(32),
                    transport=protocol, cookie_secure=secure)
    app = create_app(config)
    base = protocol + "://127.0.0.1"
    login = "lab-28" if secure else "lab-27"
    new = secrets.token_urlsafe(24)

    def check(response):
        assert response.status_code == 303
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
        assert ("; secure" in cookie) is secure

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base, headers={"Origin": base}
    ) as client:
        check(await client.post("/login", data={"username": login, "password": password}))
        first = client.cookies["session"]
        check(await client.post("/password/change", data={
            "current_password": password, "new_password": new, "command_id": str(uuid4())}))
        assert client.cookies["session"] != first
        assert (await client.get("/central/custody")).status_code == 200
        assert (await client.post("/logout", headers={"Origin": "https://other.invalid"})).status_code == 403
        check(await client.post("/logout"))
        assert "session" not in client.cookies
        check(await client.post("/login", data={"username": login, "password": new}))
        check(await client.post("/logout"))
