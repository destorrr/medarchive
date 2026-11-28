"""Административные API целевой PostgreSQL-модели."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.dependencies import get_auth, get_pg_session, require_pg_role
from medarchive.adapters.postgresql.models import User
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService

router = APIRouter(prefix="/api/admin", tags=["postgresql-admin"])
admin_only = require_pg_role("admin")


class BranchInput(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)

    @field_validator("code", "name")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Поле не должно быть пустым")
        return value


class UserCreateInput(BaseModel):
    admin_password: str = ""
    username: str = Field(min_length=1, max_length=128)
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=4)
    role: str
    branch_id: uuid.UUID | None = None


class UserUpdateInput(BaseModel):
    admin_password: str = ""
    full_name: str = Field(min_length=1, max_length=255)
    role: str
    branch_id: uuid.UUID | None = None
    password: str | None = Field(default=None, min_length=4)
    is_active: bool | None = None


def _branch_json(branch):
    return {
        "id": str(branch.id), "code": branch.code, "name": branch.name,
        "is_active": branch.is_active,
    }


def _user_json(user):
    return {
        "id": str(user.id), "username": user.username,
        "full_name": user.full_name, "role": user.role,
        "branch_id": str(user.branch_id) if user.branch_id else None,
        "is_active": user.is_active, "created_at": user.created_at.isoformat(),
    }


@router.get("/branches")
async def list_branches(
    actor: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session)
):
    return [_branch_json(item) for item in await PostgreSQLAdminService(session).list_branches()]


@router.post("/branches", status_code=201)
async def create_branch(
    data: BranchInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        branch = await PostgreSQLAdminService(session).create_branch(
            code=data.code, name=data.name, actor_id=actor.id
        )
        result = _branch_json(branch)
        await session.commit()
        return result
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Код филиала уже используется") from exc


@router.put("/branches/{branch_id}")
async def update_branch(
    branch_id: uuid.UUID, data: BranchInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        branch = await PostgreSQLAdminService(session).update_branch(
            branch_id, code=data.code, name=data.name, actor_id=actor.id
        )
        result = _branch_json(branch)
        await session.commit()
        return result
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Код филиала уже используется") from exc


@router.post("/branches/{branch_id}/deactivate")
async def deactivate_branch(
    branch_id: uuid.UUID, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        branch = await PostgreSQLAdminService(session).set_branch_active(branch_id, False, actor_id=actor.id)
        result = _branch_json(branch)
        await session.commit()
        return result
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Изменение конфликтует с ограничениями БД") from exc


@router.post("/branches/{branch_id}/activate")
async def activate_branch(
    branch_id: uuid.UUID, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        branch = await PostgreSQLAdminService(session).set_branch_active(branch_id, True, actor_id=actor.id)
        result = _branch_json(branch)
        await session.commit()
        return result
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/users")
async def list_users(
    actor: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session)
):
    return [_user_json(item) for item in await PostgreSQLAdminService(session).list_users()]


@router.post("/users", status_code=201)
async def create_user(
    request: Request, data: UserCreateInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    auth = get_auth()
    try:
        confirmed = False
        if data.role == "admin":
            from medarchive.services.postgresql_credentials import reauthenticate_admin
            await reauthenticate_admin(request, session, actor, data.admin_password)
            confirmed = True
        user = await PostgreSQLAdminService(session).create_user(
            username=data.username, full_name=data.full_name,
            password_hash=auth.hash_password(data.password),
            role=data.role, branch_id=data.branch_id, actor_id=actor.id, admin_confirmed=confirmed,
        )
        result = _user_json(user)
        await session.commit()
        return result
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Логин уже используется или нарушено ограничение БД") from exc


@router.put("/users/{user_id}")
async def update_user(
    request: Request, user_id: uuid.UUID, data: UserUpdateInput,
    actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if actor.id == user_id and (data.is_active is False or data.role != "admin"):
        raise HTTPException(status_code=409, detail="Нельзя отключить себя или снять с себя роль администратора")
    if data.password:
        raise HTTPException(422, "Используйте отдельную операцию сброса пароля")
    auth = get_auth()
    try:
        confirmed = False
        if data.role == "admin" and data.admin_password:
            from medarchive.services.postgresql_credentials import reauthenticate_admin
            await reauthenticate_admin(request, session, actor, data.admin_password)
            confirmed = True
        user = await PostgreSQLAdminService(session).update_user(
            user_id, full_name=data.full_name, role=data.role,
            branch_id=data.branch_id,
            password_hash=auth.hash_password(data.password) if data.password else None,
            is_active=data.is_active, actor_id=actor.id, admin_confirmed=confirmed,
        )
        result = _user_json(user)
        await session.commit()
        return result
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Изменение конфликтует с ограничениями БД",
        ) from exc


class CourierInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str = Field(min_length=1, max_length=255)


class CourierStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: bool


def _courier_json(courier):
    return {"id": str(courier.id), "full_name": courier.full_name, "is_active": courier.is_active}


@router.get("/couriers")
async def list_couriers(
    actor: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session)
):
    return [_courier_json(item) for item in await PostgreSQLAdminService(session).list_couriers()]


@router.post("/couriers", status_code=201)
async def create_courier(
    data: CourierInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        courier = await PostgreSQLAdminService(session).create_courier(
            full_name=data.full_name, actor_id=actor.id
        )
        result = _courier_json(courier)
        await session.commit()
        return result
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/couriers/{courier_id}")
async def rename_courier(
    courier_id: uuid.UUID, data: CourierInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        courier = await PostgreSQLAdminService(session).rename_courier(
            courier_id, full_name=data.full_name, actor_id=actor.id
        )
        result = _courier_json(courier)
        await session.commit()
        return result
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/couriers/{courier_id}/status")
async def set_courier_status(
    courier_id: uuid.UUID, data: CourierStatusInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        courier = await PostgreSQLAdminService(session).set_courier_active(
            courier_id, data.is_active, actor_id=actor.id
        )
        result = _courier_json(courier)
        await session.commit()
        return result
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class CardCorrectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.put("/users/{user_id}/permissions/{code}")
async def set_card_correct(
    user_id: uuid.UUID, code: str, data: CardCorrectInput, actor: User = Depends(admin_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        enabled = await PostgreSQLAdminService(session).set_permission(
            user_id, code=code, enabled=data.enabled, actor_id=actor.id,
        )
        await session.commit()
        return {"permission_code": code, "enabled": enabled}
    except LookupError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class ResetPasswordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    admin_password: str


@router.post("/users/{user_id}/reset-password")
async def reset_user_password(
    request: Request, user_id: uuid.UUID, data: ResetPasswordInput,
    actor: User = Depends(admin_only), session: AsyncSession = Depends(get_pg_session),
):
    from fastapi.responses import JSONResponse
    from medarchive.services.postgresql_credentials import reset_password
    temporary = await reset_password(request, session, actor, user_id, data.admin_password)
    return JSONResponse({"temporary_password": temporary}, headers={"Cache-Control": "no-store"})
