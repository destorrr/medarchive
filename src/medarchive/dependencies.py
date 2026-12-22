"""Зависимости FastAPI: БД, текущий пользователь, проверка ролей."""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from fastapi import Request, HTTPException, Depends
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.config import Config
from medarchive.adapters.postgresql.database import Database as PostgreSQLDatabase
from medarchive.adapters.postgresql.repositories import UserRepository
from medarchive.adapters.postgresql.models import User as PostgreSQLUser
from medarchive.services.auth_service import AuthService
from medarchive.services.postgresql_auth_service import PostgreSQLAuthService

_pg_db: PostgreSQLDatabase | None = None
_auth: AuthService | None = None


def init_dependencies(config: Config) -> None:
    global _pg_db, _auth
    if config.environment == "production":
        url = make_url(config.effective_database_url)
        if (url.username != "medarchive_runtime" or not url.password or not url.host
                or not url.database or url.query or url.port == 0):
            raise ValueError("Production requires a dedicated medarchive_runtime URL")
    _pg_db = PostgreSQLDatabase(config.effective_database_url)
    _auth = AuthService(secret_key=config.effective_secret_key)


async def get_pg_database() -> PostgreSQLDatabase:
    if _pg_db is None:
        raise RuntimeError(
            "PostgreSQL adapter is disabled. Set MEDARCHIVE_POSTGRES_ENABLED=true."
        )
    return _pg_db


async def get_pg_session() -> AsyncIterator[AsyncSession]:
    """Provide a PostgreSQL session; business services own transaction boundaries."""
    db = await get_pg_database()
    async with db.session_factory() as session:
        yield session


def get_auth() -> AuthService:
    if _auth is None:
        raise RuntimeError("Dependencies not initialized. Call init_dependencies first.")
    return _auth


def get_pg_auth(
    session: AsyncSession = Depends(get_pg_session),
    credentials: AuthService = Depends(get_auth),
) -> PostgreSQLAuthService:
    return PostgreSQLAuthService(UserRepository(session), credentials)


async def get_pg_current_user(
    request: Request,
    session: AsyncSession = Depends(get_pg_session),
) -> PostgreSQLUser:
    """Resolve a UUID-based PostgreSQL principal and reject disabled accounts."""
    auth = get_auth()
    token = request.cookies.get("session")
    if token is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    payload = auth.verify_session_token(token)
    if payload is None:
        raise HTTPException(status_code=401, detail="Invalid session")
    try:
        user_id = uuid.UUID(str(payload["user_id"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid session") from None

    user = await UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    import hashlib
    current_version = hashlib.sha256(user.password_hash.encode()).hexdigest()
    if (
        payload.get("credential_version") != current_version
        or payload.get("session_version") != user.session_version
    ):
        raise HTTPException(status_code=401, detail="Session revoked")
    if getattr(user, "password_change_required", False) and request.url.path not in {"/password/change", "/logout"}:
        raise HTTPException(status_code=403, detail="Необходимо сменить пароль")
    from medarchive.services.postgresql_history import allowed
    request.state.context_key = hashlib.sha256(("list-context:" + token).encode()).hexdigest()[:24]
    request.state.history_view = await allowed(session, user)
    return user


def require_pg_role(*roles: str):
    """Authorize against target PostgreSQL role names, not legacy SQLite enums."""
    allowed = frozenset(roles)

    async def dependency(user: PostgreSQLUser = Depends(get_pg_current_user)):
        if user.role not in allowed:
            raise HTTPException(status_code=403, detail="Forbidden")
        return user

    return dependency

