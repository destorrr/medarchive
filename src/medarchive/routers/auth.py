"""Роутер аутентификации: логин/логаут."""
from fastapi import APIRouter, Request, Form, Depends, HTTPException
import asyncio
from uuid import UUID, uuid4
import logging
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from medarchive.feedback import reject_field, wants_html
from medarchive.adapters.postgresql.models import User, AdminSecurityAudit
from medarchive.dependencies import get_pg_current_user, get_pg_session
from fastapi.responses import RedirectResponse
from medarchive.dependencies import get_auth, get_pg_database
from medarchive.services.auth_service import AuthService
from medarchive.services.postgresql_auth_service import PostgreSQLAuthService
from medarchive.adapters.postgresql.repositories import UserRepository
from medarchive.services.postgresql_credentials import protected_credential, audit_auth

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
                    await audit_auth(pg_session, user.id, "login")
    if retry_after is not None:
        return request.app.state.templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Слишком много попыток входа. Повторите позже.", "username": username},
            status_code=429,
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )
    if user is None:
        return request.app.state.templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Неверный логин или пароль", "username": username},
            headers={"Cache-Control": "no-store"},
            status_code=200,
        )

    token = auth.create_session_token(user)
    destination = "/admin" if user.role == "admin" else "/dashboard"
    if user.password_change_required:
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
        await audit_auth(session, user.id, "logout")
        await session.commit()


@router.post("/logout")
async def logout(request: Request):
    if request.cookies.get("session"):
        try:
            await asyncio.wait_for(_audit_logout(request), timeout=0.25)
        except HTTPException:
            pass
        except Exception:
            logging.getLogger(__name__).warning("Logout audit unavailable")
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session", path="/", httponly=True, samesite="lax",
                           secure=request.app.state.config.cookie_secure)
    return response


@router.get("/password/change")
async def password_change_page(request: Request, user: User = Depends(get_pg_current_user)):
    return request.app.state.templates.TemplateResponse(
        request, "password_change.html", {"required": user.password_change_required, "command_id": uuid4()},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/password/change")
async def password_change(
    request: Request, new_password: str = Form(...), current_password: str = Form(""),
    command_id: UUID | None = Form(None),
    user: User = Depends(get_pg_current_user), session: AsyncSession = Depends(get_pg_session),
    auth: AuthService = Depends(get_auth),
):
    def invalid_password(status, field, message):
        if not wants_html(request):
            raise HTTPException(status, message)
        reject_field(request, field, message)
        return request.app.state.templates.TemplateResponse(
            request=request, name="password_change.html", status_code=status,
            context={"required": user.password_change_required, "command_id": uuid4()},
            headers={"Cache-Control": "no-store"},
        )

    if len(new_password) < 4 or len(new_password.encode("utf-8")) > 72:
        return invalid_password(422, "new_password", "Пароль должен содержать от 4 символов до 72 байт")
    await session.execute(text("SELECT pg_advisory_xact_lock(741928363)"))
    locked = await session.get(User, user.id, populate_existing=True)
    # Revalidate the presented session after obtaining the mutation lock.
    await get_pg_current_user(request, session)
    if not locked.password_change_required and not auth.verify_password(current_password, locked.password_hash):
        return invalid_password(403, "current_password", "Неверный действующий пароль")
    if auth.verify_password(new_password, locked.password_hash):
        return invalid_password(422, "new_password", "Укажите новый пароль")
    hashed = auth.hash_password(new_password)
    if await protected_credential(session, actor=locked, target_id=locked.id, action="change", password_hash=hashed, command_id=command_id):
        await session.refresh(locked)
    else:
        locked.password_hash = hashed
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
