"""I03 administrative credential reset."""
import secrets
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import text
from medarchive.adapters.postgresql.models import User, AdminSecurityAudit
from medarchive.dependencies import get_auth, get_pg_current_user
from medarchive.services.postgresql_login_throttle import PostgreSQLLoginThrottle


async def protected_credential(session, *, actor, target_id, action, password_hash, command_id=None):
    if not await session.scalar(text(
        "SELECT to_regprocedure('public.medarchive_credential(uuid,uuid,text,text,integer)') IS NOT NULL"
    )):
        if await session.scalar(text("SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL")):
            raise RuntimeError("I10 credential command migration is required")
        return False
    params = {"actor": actor.id, "target": target_id, "action": action,
              "hash": password_hash, "version": actor.session_version}
    if await session.scalar(text(
        "SELECT to_regprocedure('public.medarchive_credential_command(uuid,uuid,text,text,integer,uuid,uuid)') IS NOT NULL"
    )):
        key = command_id or uuid4()
        result = await session.scalar(text(
            "SELECT public.medarchive_credential_command(:actor,:target,:action,:hash,:version,:key,:key)"
        ), {**params, "key": key})
        code = "ok" if result["result_code"] == "success" else result["result_code"]
    else:
        code = await session.scalar(text(
            "SELECT public.medarchive_credential(:actor,:target,:action,:hash,:version)"
        ), params)
    if code != "ok":
        raise HTTPException(404 if code == "missing" else 409 if code == "inactive" else 403,
                            "Операция с паролем недоступна")
    return True


async def audit_auth(session, user_id, action):
    if await session.scalar(text(
        "SELECT to_regprocedure('public.medarchive_auth_audit(uuid,text)') IS NOT NULL"
    )):
        code = await session.scalar(text("SELECT public.medarchive_auth_audit(:actor,:action)"),
                                    {"actor": user_id, "action": action})
        if code != "ok":
            raise HTTPException(403, "Учётная запись недоступна")
        return
    if await session.scalar(text("SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL")):
        raise RuntimeError("I10 auth audit command migration is required")
    session.add(AdminSecurityAudit(event_type="authn.login_succeeded" if action == "login" else "authn.logout",
        actor_user_id=user_id, target_user_id=user_id,
        payload={"method": "password"} if action == "login" else {}))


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


async def reset_password(request, session, actor, user_id, admin_password, command_id=None):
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
    hashed = auth.hash_password(temporary)
    if await protected_credential(session, actor=current, target_id=target.id, action="reset", password_hash=hashed, command_id=command_id):
        await session.commit()
        return temporary
    target.password_hash = hashed
    target.password_change_required = True
    target.session_version += 1
    session.add(AdminSecurityAudit(event_type="admin.credential_reset",
        actor_user_id=current.id, target_user_id=target.id, payload={"method": "temporary_password"}))
    await session.commit()
    return temporary
