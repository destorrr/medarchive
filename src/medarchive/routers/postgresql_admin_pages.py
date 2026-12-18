"""HTML-страницы администрирования для целевой PostgreSQL-модели."""
from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select, literal, union_all, text
from sqlalchemy.orm import aliased
from sqlalchemy.exc import IntegrityError
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.presentation import ZONE
from medarchive.feedback import reject_field, wants_html
from medarchive.adapters.postgresql.models import (
    AdminSecurityAudit, ArchiveSection, ArchiveShelf, Branch, Box, BoxPlacement, Card, Courier, DomainEvent, Location, Shipment, ShipmentBox, ShipmentCard, User,
)
from medarchive.dependencies import get_auth, get_pg_session, require_pg_role
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService

router = APIRouter()
admin_only = require_pg_role("admin")
ROLE_LABELS = {
    "branch": "Филиал",
    "central_office": "Центральный офис",
    "archive": "Архив",
    "admin": "Администратор",
}
ROLE_OPTIONS = [
    {"value": key, "label": value} for key, value in ROLE_LABELS.items()
]


def _context(request: Request, user: User, **extra):
    initials = "".join(part[0] for part in user.full_name.split()[:2]).upper()
    if not initials:
        initials = user.username[:1].upper()
    ctx = {
        "request": request,
        "command_key": uuid.uuid4,
        "user": user,
        "username": user.username,
        "role_label": ROLE_LABELS.get(user.role, user.role),
        "user_role_pill": ROLE_LABELS.get(user.role, user.role),
        "user_full_name": user.full_name or user.username,
        "user_initials": initials,
        "user_branch": ROLE_LABELS.get(user.role, user.role),
        "menu_items": [
            {"url": "/admin", "label": "Справочники"},
            {"url": "/admin/branches", "label": "Филиалы"},
            {"url": "/admin/users", "label": "Пользователи"},
            {"url": "/admin/couriers", "label": "Курьеры"},
            {"url": "/admin/sections", "label": "Секции / Полки"},
            {"url": "/admin/incidents", "label": "Инциденты"},
            {"url": "/admin/audit", "label": "Журнал действий"},
            {"url": "/admin/card-restore", "label": "Восстановление карт"},
        ],
    }
    ctx.update(extra)
    return ctx


def _redirect(path: str):
    return RedirectResponse(path, status_code=303)


@router.get("/admin")
async def admin_home(
    request: Request,
    user: User = Depends(admin_only),
):
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_index.html",
        context=_context(request, user),
    )


async def _directory_error(request, session, actor, page, status, message, field, values, **options):
    if not wants_html(request):
        raise HTTPException(status, detail=message)
    await session.refresh(actor)
    reject_field(request, field, message, **values)
    response = await page(request, user=actor, session=session, **options)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/admin/branches")
async def branches_page(
    request: Request,
    selected: uuid.UUID | None = None,
    create: bool = False,
    unit: str | None = None,
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    branches = await PostgreSQLAdminService(session).list_branches()
    fixed_units = list((await session.scalars(select(Location).where(Location.kind.in_(("central_office", "archive"))).order_by(Location.kind))).all())
    fixed_item = next((item for item in fixed_units if item.kind == unit), None)
    if unit and fixed_item is None:
        raise HTTPException(404)
    if sum((bool(selected), create, bool(unit))) > 1:
        raise HTTPException(400)
    selected_item = next((item for item in branches if item.id == selected), None) if selected else None
    if selected and selected_item is None:
        raise HTTPException(404)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_branches.html",
        context=_context(request, user, branches=branches, selected_item=selected_item, creating=create, fixed_units=fixed_units, fixed_item=fixed_item, error=request.query_params.get("error")),
    )


@router.post("/admin/branches")
async def branches_create(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        branch = await PostgreSQLAdminService(session).create_branch(code=code, name=name, actor_id=actor.id, command_id=command_id)
        branch_id = branch.id
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, branches_page, 409, "Код филиала уже используется",
            "name" if not name.strip() else "code", dict(code=code, name=name), create=True,
        )
    except ValueError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, branches_page, 422, str(exc),
            "name" if not name.strip() else "code", dict(code=code, name=name), create=True,
        )
    except Exception:
        await session.rollback()
        raise
    return _redirect(f"/admin/branches?selected={branch_id}")


@router.post("/admin/branches/{branch_id}/edit")
async def branches_edit(
    request: Request,
    branch_id: uuid.UUID,
    code: str = Form(...),
    name: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).update_branch(
            branch_id, code=code, name=name, actor_id=actor.id, command_id=command_id
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, branches_page, 422, str(exc),
            "name" if not name.strip() else "code", dict(code=code, name=name), selected=branch_id,
        )
    except IntegrityError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, branches_page, 409, "Код филиала уже используется",
            "name" if not name.strip() else "code", dict(code=code, name=name), selected=branch_id,
        )
    except Exception:
        await session.rollback()
        raise
    return _redirect(f"/admin/branches?selected={branch_id}")


@router.post("/admin/branches/{branch_id}/status")
async def branches_status(
    branch_id: uuid.UUID,
    is_active: bool = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).set_branch_active(
            branch_id, is_active, actor_id=actor.id, command_id=command_id
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        return _redirect("/admin/branches?" + urlencode({"selected": str(branch_id), "error": str(exc)}))
    except Exception:
        await session.rollback()
        raise
    return _redirect(f"/admin/branches?selected={branch_id}")


@router.post("/admin/system-unit/{unit_id}")
async def system_unit_change(
    unit_id: uuid.UUID,
    action: str = Form(...),
    name: str | None = Form(None),
    is_active: bool | None = Form(None),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if action not in ("update", "active"):
        raise HTTPException(422)
    try:
        unit = await PostgreSQLAdminService(session).change_system_unit(
            unit_id, actor_id=actor.id, action=action, name=name,
            active=is_active, command_id=command_id)
        kind = unit.kind
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(404, detail=str(exc)) from exc
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        unit = await session.get(Location, unit_id)
        if unit is None or unit.kind not in ("archive", "central_office"):
            raise HTTPException(404) from exc
        message = str(exc) if isinstance(exc, ValueError) else "Не удалось изменить подразделение"
        message = message.replace("этого филиала", "этого подразделения")
        return _redirect("/admin/branches?" + urlencode({"unit": unit.kind, "error": message}))
    return _redirect(f"/admin/branches?unit={kind}")


async def _system_units(session):
    units = (await session.scalars(select(Location).where(Location.kind.in_(("archive", "central_office"))))).all()
    return {unit.kind: {"name": unit.name, "active": unit.is_active} for unit in units}


@router.get("/admin/users")
async def users_page(
    request: Request,
    create: bool = False,
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    service = PostgreSQLAdminService(session)
    users = await service.list_users()
    branches = await service.list_branches()
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_users.html",
        context=_context(
            request, user, users=users, branches=branches, creating=create,
            role_options=ROLE_OPTIONS, system_units=await _system_units(session), permissions=await service.list_user_permissions(),
        ),
    )


@router.get("/admin/users/{user_id}")
async def user_detail_page(
    request: Request,
    user_id: uuid.UUID,
    tab: str = "profile",
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    employee = await session.get(User, user_id)
    if employee is None or tab not in {"profile", "permissions", "security", "history"}:
        raise HTTPException(404)
    service = PostgreSQLAdminService(session)
    events = []
    if tab == "history":
        events = (await session.execute(
            select(AdminSecurityAudit, User.full_name).outerjoin(User, User.id == AdminSecurityAudit.actor_user_id)
            .where(AdminSecurityAudit.target_user_id == user_id)
            .order_by(AdminSecurityAudit.occurred_at.desc(), AdminSecurityAudit.id.desc())
            .limit(50)
        )).all()
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_user_detail.html",
        context=_context(request, user, u=employee, tab=tab, events=events,
                         branches=await service.list_branches(), role_options=ROLE_OPTIONS, system_units=await _system_units(session),
                         permissions=await service.list_user_permissions(), audit_event=_audit_event,
                         audit_object_label=_audit_object_label, audit_result=_audit_result),
    )


@router.post("/admin/users")
async def users_create(
    request: Request,
    username: str = Form(...),
    full_name: str = Form(...),
    password: str = Form(...),
    role: str = Form(...),
    branch_id: str = Form(""),
    admin_password: str = Form(""),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    async def invalid_user(status, message, field="username"):
        return await _directory_error(
            request, session, actor, users_page, status, message, field,
            dict(username=username, full_name=full_name, role=role, branch_id=branch_id), create=True,
        )

    if len(password) < 4:
        return await invalid_user(422, "Пароль должен содержать не менее 4 символов", "password")
    try:
        confirmed = False
        if role == "admin":
            from medarchive.services.postgresql_credentials import reauthenticate_admin
            await reauthenticate_admin(request, session, actor, admin_password)
            confirmed = True
        await PostgreSQLAdminService(session).create_user(
            username=username,
            full_name=full_name,
            password_hash=get_auth().hash_password(password),
            role=role,
            branch_id=uuid.UUID(branch_id) if branch_id else None,
            actor_id=actor.id, command_id=command_id, admin_confirmed=confirmed,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        return await invalid_user(409, "Логин уже используется или нарушено ограничение БД")
    except ValueError as exc:
        await session.rollback()
        field = "username"
        if not full_name.strip():
            field = "full_name"
        elif "филиал" in str(exc).lower():
            field = "branch_id"
        return await invalid_user(422, str(exc), field)
    except Exception:
        await session.rollback()
        raise
    return _redirect("/admin/users")


@router.post("/admin/users/{user_id}/edit")
async def users_edit(
    request: Request,
    user_id: uuid.UUID,
    full_name: str = Form(...),
    role: str = Form(...),
    branch_id: str = Form(""),
    password: str = Form(""),
    is_active: bool = Form(False),
    return_detail: bool = Form(False),
    admin_password: str = Form(""),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if actor.id == user_id and (not is_active or role != "admin"):
        raise HTTPException(
            status_code=409,
            detail="Нельзя отключить себя или снять с себя роль администратора",
        )
    if password:
        raise HTTPException(422, "Используйте отдельную операцию сброса пароля")
    if password and len(password) < 4:
        raise HTTPException(
            status_code=422, detail="Пароль должен содержать не менее 4 символов"
        )
    try:
        confirmed = False
        if role == "admin" and admin_password:
            from medarchive.services.postgresql_credentials import reauthenticate_admin
            await reauthenticate_admin(request, session, actor, admin_password)
            confirmed = True
        await PostgreSQLAdminService(session).update_user(
            user_id,
            full_name=full_name,
            role=role,
            branch_id=uuid.UUID(branch_id) if branch_id else None,
            password_hash=get_auth().hash_password(password) if password else None,
            is_active=is_active,
            actor_id=actor.id, command_id=command_id, admin_confirmed=confirmed,
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Изменения не сохранены. Проверьте данные на совпадения",
        ) from exc
    except Exception:
        await session.rollback()
        raise
    return _redirect(f"/admin/users/{user_id}" if return_detail else "/admin/users")


@router.post("/admin/users/{user_id}/status")
async def users_status(
    request: Request, user_id: uuid.UUID, is_active: bool = Form(...),
    admin_password: str = Form(""), command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session),
):
    employee = await session.get(User, user_id)
    if employee is None:
        raise HTTPException(404)
    return await users_edit(request, user_id, full_name=employee.full_name,
                            role=employee.role, branch_id=str(employee.branch_id or ""),
                            password="", is_active=is_active, return_detail=True,
                            admin_password=admin_password, command_id=command_id,
                            actor=actor, session=session)


@router.post("/admin/users/{user_id}/reset-password")
async def users_reset_password(
    request: Request, user_id: uuid.UUID, admin_password: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session),
):
    from medarchive.services.postgresql_credentials import reset_password
    temporary = await reset_password(request, session, actor, user_id, admin_password, command_id=command_id)
    return request.app.state.templates.TemplateResponse(
        request, "admin/temporary_password.html", {"temporary_password": temporary},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/admin/users/{user_id}/permissions/{code}")
async def users_card_correct(
    user_id: uuid.UUID,
    code: str,
    enabled: bool = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).set_permission(
            user_id, code=code, enabled=enabled, actor_id=actor.id, command_id=command_id,
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _redirect(f"/admin/users/{user_id}?tab=permissions")


@router.get("/admin/couriers")
async def couriers_page(
    request: Request,
    selected: uuid.UUID | None = None,
    create: bool = False,
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if selected and create:
        raise HTTPException(400)
    couriers = await PostgreSQLAdminService(session).list_couriers()
    selected_item = next((item for item in couriers if item.id == selected), None) if selected else None
    if selected and selected_item is None:
        raise HTTPException(404)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_couriers.html",
        context=_context(request, user, couriers=couriers, selected_item=selected_item, creating=create),
    )


@router.post("/admin/couriers")
async def couriers_create(
    full_name: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        courier = await PostgreSQLAdminService(session).create_courier(
            full_name=full_name, actor_id=actor.id, command_id=command_id
        )
        courier_id = courier.id
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _redirect(f"/admin/couriers?selected={courier_id}")


@router.post("/admin/couriers/{courier_id}/edit")
async def couriers_edit(
    courier_id: uuid.UUID,
    full_name: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).rename_courier(
            courier_id, full_name=full_name, actor_id=actor.id, command_id=command_id
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _redirect(f"/admin/couriers?selected={courier_id}")


@router.post("/admin/couriers/{courier_id}/status")
async def couriers_status(
    courier_id: uuid.UUID,
    is_active: bool = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).set_courier_active(
            courier_id, is_active, actor_id=actor.id, command_id=command_id
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _redirect(f"/admin/couriers?selected={courier_id}")


@router.get("/admin/sections")
async def shelves_page(
    request: Request,
    selected: uuid.UUID | None = None,
    create: bool = False,
    tab: str = 'shelves',
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if tab not in ("shelves", "sections") or (selected and create):
        raise HTTPException(400)
    service = PostgreSQLAdminService(session)
    shelves = await service.list_shelves()
    section_schema = await session.scalar(text("SELECT to_regclass('public.archive_sections') IS NOT NULL"))
    sections = await service.list_sections() if section_schema else []
    if tab == "sections" and not section_schema:
        raise HTTPException(409, detail="Требуется миграция справочника секций")
    items = shelves if tab == "shelves" else sections
    selected_item = next((item for item in items if item.id == selected), None) if selected else None
    box_counts = dict((await session.execute(select(BoxPlacement.shelf_id, func.count()).where(BoxPlacement.removed_at.is_(None)).group_by(BoxPlacement.shelf_id))).all())
    section_counts = {section.name: sum(shelf.section_name == section.name for shelf in shelves) for section in sections}
    if selected and selected_item is None:
        raise HTTPException(404)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_shelves.html",
        context=_context(request, user, shelves=shelves, selected_item=selected_item, sections=sections, section_schema=section_schema, tab=tab, creating=create, box_counts=box_counts, section_counts=section_counts),
    )


@router.post("/admin/sections")
async def shelves_create(
    request: Request,
    section_name: str = Form(...),
    shelf_name: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        shelf = await PostgreSQLAdminService(session).create_shelf(
            section_name=section_name, shelf_name=shelf_name, actor_id=actor.id, command_id=command_id
        )
        shelf_id = shelf.id
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, shelves_page, 409, "Такая полка уже существует",
            "section_name" if not section_name.strip() else "shelf_name", dict(shelf_name=shelf_name, section_name=section_name), create=True,
        )
    except ValueError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, shelves_page, 422, str(exc),
            "section_name" if not section_name.strip() else "shelf_name", dict(shelf_name=shelf_name, section_name=section_name), create=True,
        )
    return _redirect(f"/admin/sections?selected={shelf_id}")


@router.post("/admin/sections/{shelf_id}/edit")
async def shelves_edit(
    request: Request,
    shelf_id: uuid.UUID,
    section_name: str = Form(...),
    shelf_name: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).update_shelf(
            shelf_id, section_name=section_name, shelf_name=shelf_name, actor_id=actor.id, command_id=command_id
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, shelves_page, 422, str(exc),
            "section_name" if not section_name.strip() else "shelf_name", dict(shelf_name=shelf_name, section_name=section_name), selected=shelf_id,
        )
    except IntegrityError as exc:
        await session.rollback()
        return await _directory_error(
            request, session, actor, shelves_page, 409, "Такая полка уже существует",
            "section_name" if not section_name.strip() else "shelf_name", dict(shelf_name=shelf_name, section_name=section_name), selected=shelf_id,
        )
    return _redirect(f"/admin/sections?selected={shelf_id}")


@router.post("/admin/sections/{shelf_id}/status")
async def shelves_status(
    shelf_id: uuid.UUID,
    is_active: bool = Form(...),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLAdminService(session).set_shelf_active(
            shelf_id, is_active, actor_id=actor.id, command_id=command_id
        )
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _redirect(f"/admin/sections?selected={shelf_id}")


@router.post("/admin/archive-section")
async def archive_section_change(
    action: str = Form(...),
    section_id: uuid.UUID | None = Form(None),
    name: str | None = Form(None),
    is_active: bool | None = Form(None),
    command_id: uuid.UUID | None = Form(None),
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if action not in ("create", "update", "active") or (action != "create" and section_id is None):
        raise HTTPException(422)
    try:
        section = await PostgreSQLAdminService(session).change_section(
            actor_id=actor.id, action=action, section_id=section_id, name=name,
            active=is_active, command_id=command_id,
        )
        selected = section.id
        await session.commit()
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(404, detail=str(exc)) from exc
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        raise HTTPException(409, detail=str(exc) if isinstance(exc, ValueError) else "Секция уже существует") from exc
    return _redirect(f"/admin/sections?tab=sections&selected={selected}")


AUDIT_EVENT_LABELS = {
    "admin.card_restored": "Восстановление медицинской карты",
    "admin.user_created": "Создание сотрудника",
    "admin.user_updated": "Сохранение профиля",
    "admin.user_role_changed": "Изменение роли",
    "admin.user_activated": "Активация сотрудника",
    "admin.user_deactivated": "Деактивация сотрудника",
    "admin.permission_granted": "Назначение полномочия",
    "admin.permission_revoked": "Отзыв полномочия",
    "admin.credential_reset": "Сброс пароля",
    "authn.password_changed": "Изменение пароля",
    "authn.login_succeeded": "Вход в систему",
    "authn.logout": "Выход из системы",
}
for _kind, _label in (("branch", "филиала"), ("courier", "курьера"),
                      ("shelf", "полки"), ("section", "секции"), ("system_unit", "подразделения")):
    for _action, _title in (("created", "Создание"), ("updated", "Изменение"),
                            ("renamed", "Переименование"), ("activated", "Активация"),
                            ("deactivated", "Деактивация")):
        AUDIT_EVENT_LABELS[f"admin.{_kind}_{_action}"] = f"{_title} {_label}"

AUDIT_OBJECT_LABELS = {
    "card": "Медицинская карта", "user_permission": "Полномочие",
    "user": "Сотрудник", "branch": "Филиал", "courier": "Курьер",
    "archive_shelf": "Архивная полка", "archive_section": "Секция архива", "system_unit": "Подразделение",
}


def _audit_event(event_type, payload):
    label = AUDIT_EVENT_LABELS.get(event_type, "Другое событие")
    if event_type in ("admin.permission_granted", "admin.permission_revoked"):
        code = payload.get("permission_code") if isinstance(payload, dict) else None
        permission = {
            "history_view": "Просмотр истории объектов",
            "card_correct": "Исправление данных карты",
            "dashboard_view": "Управленческая аналитика",
            "card_writeoff_execute": "Исполнение списания карт",
            "placement_correct": "Исправление размещения",
        }.get(code) if isinstance(code, str) else None
        if permission:
            return f"{label} «{permission}»"
    return label


def _audit_result(payload, event_type=None):
    value = payload.get("result") if isinstance(payload, dict) else None
    if value in ("success", "ok"):
        return "Успешно"
    if value in ("denied", "failure", "failed", "error"):
        return "Отказ" if value == "denied" else "Ошибка"
    # These event types are written only after their successful operation.
    if event_type in AUDIT_EVENT_LABELS:
        return "Успешно"
    return "—"


def _audit_object_label(kind, payload, fallback=None):
    label = AUDIT_OBJECT_LABELS.get(kind, "Другой объект")
    payload = payload if isinstance(payload, dict) else {}
    fields = {
        "user": ("full_name", "username"), "branch": ("name", "code"),
        "courier": ("full_name",), "archive_section": ("name",),
        "system_unit": ("name",), "archive_shelf": ("section_name", "shelf_name"),
    }.get(kind, ())
    for snapshot in (payload.get("after"), payload, payload.get("before")):
        if not isinstance(snapshot, dict):
            continue
        values = [snapshot.get(key) for key in fields]
        values = [v for v in values if isinstance(v, str) and v.strip()]
        if values:
            return label + ": " + " / ".join(values)
    return label + (": " + fallback + " (текущее наименование)" if fallback else "")


@router.get("/admin/audit")
async def admin_audit_page(
    request: Request,
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
    event_type: str = "",
    aggregate_type: str = "",
    actor_id: uuid.UUID | None = None,
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
):
    """Read-only, paginated view of the append-only event journal."""
    page = max(1, page)
    # This page is specifically the administrative audit surface. Keep clinical
    # workflow events (which may carry patient-related context) in their own views.
    # Transitional read model: preserve legacy administrative history and
    # include the new authoritative security events without duplicating writes.
    journal = union_all(
        select(DomainEvent.id, DomainEvent.event_type, DomainEvent.aggregate_type,
               DomainEvent.aggregate_id, DomainEvent.actor_user_id,
               DomainEvent.occurred_at, DomainEvent.payload,
               literal("legacy").label("source"))
        .where(DomainEvent.event_type.like("admin.%"),
               ~select(AdminSecurityAudit.id).where(AdminSecurityAudit.legacy_event_id == DomainEvent.id).exists()),
        select(AdminSecurityAudit.id, AdminSecurityAudit.event_type,
               AdminSecurityAudit.aggregate_type,
               func.coalesce(AdminSecurityAudit.aggregate_id, AdminSecurityAudit.target_user_id).label("aggregate_id"),
               AdminSecurityAudit.actor_user_id, AdminSecurityAudit.occurred_at,
               AdminSecurityAudit.payload, literal("security").label("source")),
    ).subquery()
    filters = []
    parsed_from = None
    parsed_to = None
    try:
        if date_from:
            parsed_from = date.fromisoformat(date_from)
        if date_to:
            parsed_to = date.fromisoformat(date_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Дата должна быть в формате ГГГГ-ММ-ДД") from exc
    if parsed_from and parsed_to and parsed_to < parsed_from:
        raise HTTPException(status_code=422, detail="Начальная дата не может быть позже конечной")
    if event_type:
        filters.append(journal.c.event_type == event_type)
    if aggregate_type:
        filters.append(journal.c.aggregate_type == aggregate_type)
    if actor_id:
        filters.append(journal.c.actor_user_id == actor_id)
    if parsed_from:
        filters.append(journal.c.occurred_at >= datetime.combine(parsed_from, time.min, tzinfo=ZONE))
    if parsed_to:
        filters.append(journal.c.occurred_at <= datetime.combine(parsed_to, time.max, tzinfo=ZONE))

    total = await session.scalar(
        select(func.count()).select_from(journal).where(*filters)
    ) or 0
    page_size = 50
    rows = (await session.execute(
        select(journal, User.full_name.label('actor_name'), User.username.label('actor_username'))
        .outerjoin(User, User.id == journal.c.actor_user_id)
        .where(*filters)
        .order_by(journal.c.occurred_at.desc(), journal.c.source, journal.c.id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    )).all()
    object_names = {}
    for kind, model, columns in (
        ("user", User, (User.full_name,)),
        ("branch", Branch, (Branch.name,)),
        ("courier", Courier, (Courier.full_name,)),
        ("archive_shelf", ArchiveShelf, (ArchiveShelf.section_name, ArchiveShelf.shelf_name)),
        ("archive_section", ArchiveSection, (ArchiveSection.name,)),
        ("system_unit", Location, (Location.name,)),
    ):
        ids = {row.aggregate_id for row in rows if row.aggregate_type == kind and row.aggregate_id}
        if not ids:
            continue
        if kind == "archive_section" and not await session.scalar(text("SELECT to_regclass('public.archive_sections') IS NOT NULL")):
            continue
        for item in (await session.execute(select(model.id, *columns).where(model.id.in_(ids)))).all():
            object_names[(kind, item[0])] = " / ".join(item[1:])
    events = [
        {
            "event": row,
            "actor_name": row.actor_name or "Не указан",
            "actor_username": row.actor_username or "",
            "event_label": _audit_event(row.event_type, row.payload),
            "object_label": _audit_object_label(row.aggregate_type, row.payload, object_names.get((row.aggregate_type, row.aggregate_id))),
            "result_label": _audit_result(row.payload, row.event_type),
        }
        for row in rows
    ]
    event_types = list((await session.scalars(
        select(journal.c.event_type).distinct().order_by(journal.c.event_type)
    )).all())
    aggregate_types = list((await session.scalars(
        select(journal.c.aggregate_type).distinct().order_by(journal.c.aggregate_type)
    )).all())
    actors = list((await session.scalars(
        select(User).join(journal, journal.c.actor_user_id == User.id)
        .distinct().order_by(User.full_name, User.username)
    )).all())
    query = {
        "event_type": event_type,
        "aggregate_type": aggregate_type,
        "actor_id": str(actor_id) if actor_id else "",
        "date_from": date_from,
        "date_to": date_to,
    }
    filter_summary = []
    if event_type:
        filter_summary.append(("Событие", AUDIT_EVENT_LABELS.get(event_type, "Другой тип события")))
    if aggregate_type:
        filter_summary.append(("Объект", AUDIT_OBJECT_LABELS.get(aggregate_type, "Другой тип объекта")))
    if actor_id:
        actor_name = next((a.full_name for a in actors if a.id == actor_id), "Не найден")
        filter_summary.append(("Инициатор", actor_name))
    if parsed_from:
        filter_summary.append(("С", parsed_from.strftime("%d.%m.%Y")))
    if parsed_to:
        filter_summary.append(("По", parsed_to.strftime("%d.%m.%Y")))

    def page_url(target_page: int) -> str:
        params = {key: value for key, value in query.items() if value}
        params["page"] = target_page
        return "/admin/audit?" + urlencode(params)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_audit.html",
        context=_context(
            request, user, events=events, event_types=event_types,
            aggregate_types=aggregate_types, actors=actors,
            selected_event_type=event_type, selected_aggregate_type=aggregate_type,
            selected_actor_id=str(actor_id) if actor_id else "",
            date_from=date_from, date_to=date_to, page=page,
            total=total, page_size=page_size, filter_summary=filter_summary,
            has_previous=page > 1, has_next=page * page_size < total,
            previous_url=page_url(page - 1), next_url=page_url(page + 1),
        ),
    )


@router.get("/admin/incidents")
async def incidents_page(
    request: Request,
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    source = aliased(Location)
    target = aliased(Location)
    rows = (
        await session.execute(
            select(Shipment, source.name, target.name, Courier.full_name)
            .join(source, source.id == Shipment.from_location_id)
            .join(target, target.id == Shipment.to_location_id)
            .join(Courier, Courier.id == Shipment.courier_id)
            .where(Shipment.exception_at.is_not(None), Shipment.exception_note.is_not(None))
            .order_by(Shipment.exception_at.desc(), Shipment.shipment_number.desc())
        )
    ).all()
    incidents = [
        {
            "shipment": shipment,
            "source_name": source_name,
            "target_name": target_name,
            "courier_name": courier_name,
        }
        for shipment, source_name, target_name, courier_name in rows
    ]
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_incidents.html",
        context=_context(request, user, incidents=incidents),
    )


@router.get("/admin/incidents/{shipment_id}")
async def incident_detail_page(
    shipment_id: uuid.UUID,
    request: Request,
    user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    source = aliased(Location)
    target = aliased(Location)
    row = await session.execute(
        select(Shipment, source.name, target.name, Courier.full_name, User.full_name)
        .join(source, source.id == Shipment.from_location_id)
        .join(target, target.id == Shipment.to_location_id)
        .join(Courier, Courier.id == Shipment.courier_id)
        .outerjoin(User, User.id == Shipment.exception_by)
        .where(
            Shipment.id == shipment_id,
            Shipment.exception_at.is_not(None),
            Shipment.exception_note.is_not(None),
        )
    )
    detail = row.first()
    if detail is None:
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    shipment, source_name, target_name, courier_name, reporter_name = detail
    cargo_rows = (
        await session.execute(
            select(Card.card_number, Card.full_name, ShipmentCard.box_id, Box.box_number, Card.service_year, Card.origin_branch_name)
            .join(ShipmentCard, ShipmentCard.card_id == Card.id)
            .outerjoin(Box, Box.id == ShipmentCard.box_id)
            .where(ShipmentCard.shipment_id == shipment_id)
            .order_by(Card.card_number)
        )
    ).all()
    box_rows = (
        await session.execute(
            select(Box.box_number, Box.id)
            .join(ShipmentBox, ShipmentBox.box_id == Box.id)
            .where(ShipmentBox.shipment_id == shipment_id)
            .order_by(Box.box_number)
        )
    ).all()
    resolution_row = await session.execute(
        select(DomainEvent, User.full_name)
        .outerjoin(User, User.id == DomainEvent.actor_user_id)
        .where(
            DomainEvent.aggregate_type == "shipment",
            DomainEvent.aggregate_id == shipment_id,
            DomainEvent.event_type == "shipment.exception_resolved",
        )
        .order_by(DomainEvent.id.desc())
        .limit(1)
    )
    resolution_data = resolution_row.first()
    resolution = None
    if resolution_data is not None:
        resolution_event, resolution_actor = resolution_data
        resolution = {
            "occurred_at": resolution_event.occurred_at,
            "actor_name": resolution_actor,
            "note": resolution_event.payload.get("resolution_note"),
        }
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/postgresql_incident_detail.html",
        context=_context(
            request, user, shipment=shipment, source_name=source_name,
            target_name=target_name, courier_name=courier_name,
            reporter_name=reporter_name, resolution=resolution,
            cargo=[{
                "card_number": card_number, "full_name": full_name, "year": year, "origin": origin,
                "box_id": box_id, "box_number": box_number,
            } for card_number, full_name, box_id, box_number, year, origin in cargo_rows],
            boxes=[{"box_number": number, "id": box_id} for number, box_id in box_rows],
        ),
    )


@router.get("/admin/card-restore")
async def card_restore_page(
    request: Request, query: str = "", message: str | None = None,
    error: str | None = None, user: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    cards = []
    if query.strip():
        cards = (await session.execute(select(Card).where(
            Card.status == "written_off", Card.full_name.ilike("%" + query.strip() + "%")
        ).order_by(Card.full_name, Card.card_number))).scalars().all()
    return request.app.state.templates.TemplateResponse(
        request=request, name="admin/postgresql_card_restore.html",
        context=_context(request, user, cards=cards, query=query, success=message, error=error),
    )


@router.post("/admin/card-restore")
async def card_restore_action(
    request: Request, card_id: uuid.UUID = Form(...), reason: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session),
):
    from medarchive.services.postgresql_card_writeoff import PostgreSQLCardWriteoffRequests
    try:
        await PostgreSQLCardWriteoffRequests(session).restore(
            card_id=card_id, actor_id=user.id, reason=reason, command_id=command_id)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        if wants_html(request):
            await session.refresh(user)
            card = await session.scalar(select(Card).where(Card.id == card_id, Card.status == "written_off"))
            if card is not None:
                message = str(exc) if isinstance(exc, ValueError) else "Операция не выполнена."
                reject_field(request, "reason", message, reason=reason)
                return request.app.state.templates.TemplateResponse(
                    request=request, name="admin/postgresql_card_restore.html",
                    context=_context(request, user, cards=[card], query=""),
                    headers={"Cache-Control": "no-store"},
                )
        return _redirect("/admin/card-restore?" + urlencode({
            "error": str(exc) if isinstance(exc, ValueError) else "Операция не выполнена."}))
    return _redirect("/admin/card-restore?" + urlencode({"message": "Карта восстановлена."}))
