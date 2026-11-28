"""I03 administrative credential reset."""
import secrets
from fastapi import HTTPException
from sqlalchemy import text
from medarchive.adapters.postgresql.models import User, AdminSecurityAudit
from medarchive.dependencies import get_auth, get_pg_current_user
from medarchive.services.postgresql_login_throttle import PostgreSQLLoginThrottle


async def reauthenticate_admin(request, session, actor, admin_password):
    await session.execute(text("SELECT pg_advisory_xact_lock(741928363)"))
    current = await session.get(User, actor.id, with_for_update=True, populate_existing=True)
    await get_pg_current_user(request, session)
    if current is None or not current.is_active or current.role != "admin":
        raise HTTPException(403, "Требуется действующий администратор")
    config = request.app.state.config
    ip = request.client.host if request.client else "unknown"
    throttle = PostgreSQLLoginThrottle(session, config.effective_secret_key)
    await throttle.lock_buckets(current.username, ip)
    retry = await throttle.retry_after(current.username, ip)
    if retry is not None:
        raise HTTPException(429, "Слишком много попыток", headers={"Retry-After": str(retry)})
    auth = get_auth()
    if not auth.verify_password(admin_password, current.password_hash):
        await throttle.record_failure(current.username, ip)
        await session.commit()
        raise HTTPException(403, "Неверный действующий пароль")
    await throttle.clear_identity_failures(current.username, ip)
    return current


async def reset_password(request, session, actor, user_id, admin_password):
    if actor.id == user_id:
        raise HTTPException(409, "Нельзя сбрасывать собственный пароль")
    current = await reauthenticate_admin(request, session, actor, admin_password)
    auth = get_auth()
    target = await session.get(User, user_id, with_for_update=True)
    if target is None:
        raise HTTPException(404, "Пользователь не найден")
    if not target.is_active:
        raise HTTPException(409, "Учётная запись неактивна")
    temporary = secrets.token_urlsafe(24)
    target.password_hash = auth.hash_password(temporary)
    target.password_change_required = True
    target.session_version += 1
    session.add(AdminSecurityAudit(event_type="admin.credential_reset",
        actor_user_id=current.id, target_user_id=target.id, payload={"method": "temporary_password"}))
    await session.commit()
    return temporary
