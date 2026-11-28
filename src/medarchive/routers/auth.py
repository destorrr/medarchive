"""Роутер аутентификации: логин/логаут."""
from fastapi import APIRouter, Request, Form, Depends, HTTPException
import asyncio
import logging
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from medarchive.adapters.postgresql.models import User, AdminSecurityAudit
from medarchive.dependencies import get_pg_current_user, get_pg_session
from fastapi.responses import RedirectResponse
from medarchive.dependencies import get_auth, get_pg_database, get_db
from medarchive.adapters.sqlite.database import Database
from medarchive.services.auth_service import AuthService
from medarchive.services.postgresql_auth_service import PostgreSQLAuthService
from medarchive.adapters.postgresql.repositories import UserRepository

router = APIRouter()


@router.get("/login")
async def login_page(request: Request):
    return request.app.state.templates.TemplateResponse(request, "login.html")


@router.post("/login")
async def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    auth: AuthService = Depends(get_auth),
):
    config = request.app.state.config
    if config.auth_backend == "postgresql":
        pg_db = await get_pg_database()
        client_ip = request.client.host if request.client is not None else "unknown"
        from medarchive.services.postgresql_login_throttle import PostgreSQLLoginThrottle

        retry_after = None
        async with pg_db.session_factory() as pg_session:
            async with pg_session.begin():
                throttle = PostgreSQLLoginThrottle(
                    pg_session, config.effective_secret_key
                )
                await throttle.lock_buckets(username, client_ip)
                retry_after = await throttle.retry_after(username, client_ip)
                if retry_after is None:
                    pg_auth = PostgreSQLAuthService(UserRepository(pg_session), auth)
                    user = await pg_auth.authenticate(username, password)
                    if user is None:
                        await throttle.record_failure(username, client_ip)
                    else:
                        await throttle.clear_identity_failures(username, client_ip)
                        pg_session.add(AdminSecurityAudit(
                            event_type="authn.login_succeeded", actor_user_id=user.id,
                            target_user_id=user.id, payload={"method": "password"},
                        ))
        if retry_after is not None:
            return request.app.state.templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Слишком много попыток входа. Повторите позже."},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        if user is None:
            return request.app.state.templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Неверный логин или пароль"},
                status_code=200,
            )
    else:
        db = await get_db()
        row = await db.fetch_one("SELECT * FROM users WHERE username = ?", (username,))
        if row is None or not auth.verify_password(password, row["password_hash"]):
            return request.app.state.templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Неверный логин или пароль"},
                status_code=200,
            )

        from medarchive.domain.models import User
        user = User.from_row(row)

    token = auth.create_session_token(user)
    destination = "/admin" if config.auth_backend == "postgresql" and user.role == "admin" else "/dashboard"
    if config.auth_backend == "postgresql" and user.password_change_required:
        destination = "/password/change"
    response = RedirectResponse(url=destination, status_code=303)
    response.set_cookie(
        "session",
        token,
        httponly=True,
        secure=config.cookie_secure,
        samesite="lax",
        max_age=60 * 60 * 12,
        path="/",
    )
    return response


async def _audit_logout(request: Request):
    pg_db = await get_pg_database()
    async with pg_db.session_factory() as session:
        user = await get_pg_current_user(request, session)
        session.add(AdminSecurityAudit(
            event_type="authn.logout", actor_user_id=user.id,
            target_user_id=user.id, payload={},
        ))
        await session.commit()


@router.post("/logout")
async def logout(request: Request):
    if request.app.state.config.auth_backend == "postgresql" and request.cookies.get("session"):
        try:
            await asyncio.wait_for(_audit_logout(request), timeout=0.25)
        except HTTPException:
            pass
        except Exception:
            logging.getLogger(__name__).warning("Logout audit unavailable")
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session", path="/")
    return response


@router.get("/password/change")
async def password_change_page(request: Request, user: User = Depends(get_pg_current_user)):
    return request.app.state.templates.TemplateResponse(
        request, "password_change.html", {"required": user.password_change_required},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/password/change")
async def password_change(
    request: Request, new_password: str = Form(...), current_password: str = Form(""),
    user: User = Depends(get_pg_current_user), session: AsyncSession = Depends(get_pg_session),
    auth: AuthService = Depends(get_auth),
):
    if len(new_password) < 4 or len(new_password.encode("utf-8")) > 72:
        raise HTTPException(422, "Пароль должен содержать от 4 символов до 72 байт")
    await session.execute(text("SELECT pg_advisory_xact_lock(741928363)"))
    locked = await session.get(User, user.id, with_for_update=True, populate_existing=True)
    # Revalidate the presented session after obtaining the mutation lock.
    await get_pg_current_user(request, session)
    if not locked.password_change_required and not auth.verify_password(current_password, locked.password_hash):
        raise HTTPException(403, "Неверный действующий пароль")
    if auth.verify_password(new_password, locked.password_hash):
        raise HTTPException(422, "Укажите новый пароль")
    locked.password_hash = auth.hash_password(new_password)
    locked.password_change_required = False
    locked.session_version += 1
    session.add(AdminSecurityAudit(event_type="authn.password_changed",
        actor_user_id=locked.id, target_user_id=locked.id, payload={}))
    await session.flush()
    token = auth.create_session_token(locked)
    destination = "/admin" if locked.role == "admin" else "/dashboard"
    await session.commit()
    response = RedirectResponse(destination, status_code=303)
    response.set_cookie("session", token, httponly=True, secure=request.app.state.config.cookie_secure,
                        samesite="lax", max_age=60 * 60 * 12, path="/")
    return response
