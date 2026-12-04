"""Администрирование целевой PostgreSQL-модели.

Все изменения выполняются в транзакции вызывающего кода. Филиалы и пользователи
не удаляются физически: отключение сохраняет ссылки и историю операций.
"""
from __future__ import annotations

import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    AdminSecurityAudit, ArchiveSection, ArchiveShelf, Box, BoxPlacement, Branch, Card, CardPlacement, Courier, DomainEvent, Location, Shipment, User, UserPermission,
)
from medarchive.adapters.postgresql.repositories import UserRepository


VALID_ROLES = {"branch", "central_office", "archive", "admin"}


class PostgreSQLAdminService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.users = UserRepository(session)

    async def _audit_admin_change(self, event_type: str, aggregate_type: str, aggregate_id: uuid.UUID, actor_id: uuid.UUID | None, payload: dict) -> None:
        persisted_actor_id = actor_id if actor_id is not None and await self.session.get(User, actor_id) is not None else None
        self.session.add(AdminSecurityAudit(
            event_type=event_type, aggregate_type=aggregate_type, aggregate_id=aggregate_id,
            actor_user_id=persisted_actor_id, payload=payload,
        ))
        await self.session.flush()

    async def _protected_directory(self, *, actor_id, kind, action, object_id=None, first=None, second=None, active=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_directory(uuid,text,text,uuid,text,text,boolean)') IS NOT NULL"
        )):
            return None
        params = {"actor": actor_id, "kind": kind, "action": action, "id": object_id,
            "first": first, "second": second, "active": active}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_directory_command(uuid,text,text,uuid,text,text,boolean,uuid,uuid)') IS NOT NULL")):
            from types import SimpleNamespace
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_directory_command(:actor,:kind,:action,:id,:first,:second,:active,:key,:key)"), {**params, "key": key})
            row = SimpleNamespace(result_code="ok" if result["result_code"] == "success" else result["result_code"], object_id=uuid.UUID(result["result_payload"]["object_id"]) if result["result_code"] == "success" else None)
        else:
            row = (await self.session.execute(text("SELECT * FROM public.medarchive_directory(:actor,:kind,:action,:id,:first,:second,:active)"), params)).one()
        if row.result_code == "missing":
            raise LookupError("Запись не найдена")
        if row.result_code == "location":
            raise RuntimeError("Для филиала отсутствует логистическая локация")
        if row.result_code != "ok":
            raise ValueError({
                "scope": "Требуется действующий администратор",
                "fields": "Заполните обязательные поля",
                "duplicate": "Запись с таким названием уже существует",
                "requests": "Есть незавершённые заявки",
                "section_occupied": "Нельзя деактивировать секцию с активными полками или размещёнными картами и коробками",
                "section_inactive": "Выберите активную секцию",
                "users": "Сначала отключите пользователей этого филиала",
                "inventory": "Нельзя отключить филиал: на его балансе остаются карты или коробки",
                "shipments": "Нельзя отключить филиал: есть незавершённые отправления",
                "occupied": "Сначала снимите все коробки и карты с этой полки",
            }.get(row.result_code, "Операция недоступна"))
        model = {"branch": Branch, "courier": Courier, "shelf": ArchiveShelf, "section": ArchiveSection, "system_unit": Location}[kind]
        return await self.session.get(model, row.object_id, populate_existing=True)

    async def change_system_unit(self, unit_id: uuid.UUID, *, actor_id: uuid.UUID,
                                 action: str, name: str | None = None,
                                 active: bool | None = None, command_id: uuid.UUID | None = None) -> Location:
        result = await self._protected_directory(actor_id=actor_id, kind="system_unit",
            action=action, object_id=unit_id, first=name, active=active, command_id=command_id)
        if result is None:
            raise RuntimeError("Защищённая команда подразделений отсутствует")
        return result

    async def list_branches(self) -> list[Branch]:
        result = await self.session.execute(
            select(Branch).order_by(Branch.code, Branch.name)
        )
        return list(result.scalars().all())

    async def create_branch(self, *, code: str, name: str, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> Branch:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="branch", action="create", first=code, second=name)
        if protected is not None:
            return protected
        code, name = code.strip(), name.strip()
        if not code or not name:
            raise ValueError("Код и название филиала обязательны")
        branch = Branch(code=code, name=name, is_active=True)
        self.session.add(branch)
        await self.session.flush()
        self.session.add(Location(
            kind="branch", branch_id=branch.id, name=name, is_active=True
        ))
        await self.session.flush()
        await self._audit_admin_change("admin.branch_created", "branch", branch.id, actor_id, {"code": branch.code, "name": branch.name})
        return branch

    async def update_branch(
        self, branch_id: uuid.UUID, *, code: str, name: str, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> Branch:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="branch", action="update", object_id=branch_id, first=code, second=name)
        if protected is not None:
            return protected
        branch = await self.session.get(Branch, branch_id, with_for_update=True)
        if branch is None:
            raise LookupError("Филиал не найден")
        code, name = code.strip(), name.strip()
        if not code or not name:
            raise ValueError("Код и название филиала обязательны")
        before = {"code": branch.code, "name": branch.name}
        branch.code, branch.name = code, name
        result = await self.session.execute(
            select(Location).where(
                Location.kind == "branch", Location.branch_id == branch.id
            ).with_for_update()
        )
        location = result.scalar_one_or_none()
        if location is None:
            raise RuntimeError("Для филиала отсутствует логистическая локация")
        location.name = name
        await self.session.flush()
        await self._audit_admin_change("admin.branch_updated", "branch", branch.id, actor_id, {"before": before, "after": {"code": branch.code, "name": branch.name}})
        return branch

    async def set_branch_active(self, branch_id: uuid.UUID, active: bool, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> Branch:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="branch", action="active", object_id=branch_id, active=active)
        if protected is not None:
            return protected
        branch = await self.session.get(Branch, branch_id, with_for_update=True)
        if branch is None:
            raise LookupError("Филиал не найден")
        if not active:
            active_users = await self.session.scalar(
                select(func.count()).select_from(User).where(
                    User.branch_id == branch.id, User.is_active.is_(True)
                )
            )
            if active_users:
                raise ValueError("Сначала отключите пользователей этого филиала")
            # Lock the logistics location before checking inventory. All workflows
            # that create or move branch inventory take this same lock, so a
            # concurrent intake/transfer cannot slip in after these checks.
            location = await self.session.scalar(
                select(Location).where(
                    Location.kind == "branch", Location.branch_id == branch.id
                ).with_for_update()
            )
            if location is None:
                raise RuntimeError("Для филиала отсутствует логистическая локация")
            location_id = location.id
            cards = await self.session.scalar(
                select(func.count()).select_from(Card).where(
                    Card.current_location_id == location_id
                )
            )
            boxes = await self.session.scalar(
                select(func.count()).select_from(Box).where(
                    Box.current_location_id == location_id,
                    Box.status == "active",
                )
            )
            active_shipments = await self.session.scalar(
                select(func.count()).select_from(Shipment).where(
                    (Shipment.from_location_id == location_id)
                    | (Shipment.to_location_id == location_id),
                    Shipment.status.in_(("draft", "in_transit", "exception")),
                )
            )
            if cards or boxes:
                raise ValueError(
                    "Нельзя отключить филиал: на его балансе остаются карты или коробки"
                )
            if active_shipments:
                raise ValueError(
                    "Нельзя отключить филиал: есть незавершённые отправления"
                )
        previous_active = branch.is_active
        branch.is_active = active
        if active:
            result = await self.session.execute(
                select(Location).where(
                    Location.kind == "branch", Location.branch_id == branch.id
                ).with_for_update()
            )
            location = result.scalar_one_or_none()
            if location is None:
                raise RuntimeError("Для филиала отсутствует логистическая локация")
        location.is_active = active
        await self.session.flush()
        if previous_active != active:
            event = "admin.branch_activated" if active else "admin.branch_deactivated"
            await self._audit_admin_change(event, "branch", branch.id, actor_id, {"code": branch.code, "is_active": active})
        return branch

    async def list_couriers(self) -> list[Courier]:
        result = await self.session.execute(
            select(Courier).order_by(Courier.full_name, Courier.id)
        )
        return list(result.scalars().all())

    async def _validate_courier_name(
        self, full_name: str, exclude_id: uuid.UUID | None = None
    ) -> str:
        full_name = " ".join(full_name.split())
        if not full_name or len(full_name) > 255:
            raise ValueError("Укажите ФИО курьера (до 255 символов)")
        # Serialize directory name changes, including inactive records.
        await self.session.execute(text("SELECT pg_advisory_xact_lock(741928364)"))
        rows = await self.session.execute(select(Courier.id, Courier.full_name))
        if any(
            item_id != exclude_id and " ".join(name.split()).casefold() == full_name.casefold()
            for item_id, name in rows
        ):
            raise ValueError("Курьер с таким ФИО уже существует")
        return full_name

    async def create_courier(
        self, *, full_name: str, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> Courier:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="courier", action="create", first=full_name)
        if protected is not None:
            return protected
        full_name = await self._validate_courier_name(full_name)
        courier = Courier(full_name=full_name, is_active=True)
        self.session.add(courier)
        await self.session.flush()
        await self._audit_admin_change("admin.courier_created", "courier", courier.id, actor_id, {"full_name": courier.full_name})
        return courier

    async def rename_courier(
        self, courier_id: uuid.UUID, *, full_name: str, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> Courier:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="courier", action="update", object_id=courier_id, first=full_name)
        if protected is not None:
            return protected
        full_name = await self._validate_courier_name(full_name, exclude_id=courier_id)
        courier = await self.session.get(Courier, courier_id, with_for_update=True)
        if courier is None:
            raise LookupError("Курьер не найден")
        before = courier.full_name
        if before != full_name:
            courier.full_name = full_name
            await self.session.flush()
            await self._audit_admin_change(
                "admin.courier_renamed", "courier", courier.id, actor_id,
                {"before": {"full_name": before}, "after": {"full_name": full_name}},
            )
        return courier

    async def set_courier_active(
        self, courier_id: uuid.UUID, active: bool, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> Courier:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="courier", action="active", object_id=courier_id, active=active)
        if protected is not None:
            return protected
        courier = await self.session.get(Courier, courier_id, with_for_update=True)
        if courier is None:
            raise LookupError("Курьер не найден")
        # Existing assignments remain valid; only new assignments require an active courier.
        previous_active = courier.is_active
        courier.is_active = active
        await self.session.flush()
        if previous_active != active:
            event = "admin.courier_activated" if active else "admin.courier_deactivated"
            await self._audit_admin_change(event, "courier", courier.id, actor_id, {"full_name": courier.full_name, "is_active": active})
        return courier

    async def list_sections(self) -> list[ArchiveSection]:
        return list((await self.session.scalars(select(ArchiveSection).order_by(ArchiveSection.name))).all())

    async def change_section(self, *, actor_id: uuid.UUID, action: str,
                             section_id: uuid.UUID | None = None, name: str | None = None,
                             active: bool | None = None, command_id: uuid.UUID | None = None) -> ArchiveSection:
        if not await self.session.scalar(text("SELECT to_regclass('public.archive_sections') IS NOT NULL")):
            raise ValueError("Требуется миграция справочника секций")
        result = await self._protected_directory(actor_id=actor_id, kind="section", action=action,
            object_id=section_id, first=name, active=active, command_id=command_id)
        if result is None:
            raise RuntimeError("Защищённая команда секций отсутствует")
        return result

    async def list_shelves(self) -> list[ArchiveShelf]:
        result = await self.session.execute(
            select(ArchiveShelf).order_by(
                ArchiveShelf.section_name, ArchiveShelf.shelf_name
            )
        )
        return list(result.scalars().all())

    async def create_shelf(
        self, *, section_name: str, shelf_name: str, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> ArchiveShelf:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="shelf", action="create", first=section_name, second=shelf_name)
        if protected is not None:
            return protected
        section_name, shelf_name = section_name.strip(), shelf_name.strip()
        if not section_name or not shelf_name:
            raise ValueError("Секция и номер полки обязательны")
        shelf = ArchiveShelf(
            section_name=section_name, shelf_name=shelf_name, is_active=True
        )
        self.session.add(shelf)
        await self.session.flush()
        await self._audit_admin_change("admin.shelf_created", "archive_shelf", shelf.id, actor_id, {"section_name": shelf.section_name, "shelf_name": shelf.shelf_name})
        return shelf

    async def update_shelf(
        self, shelf_id: uuid.UUID, *, section_name: str, shelf_name: str, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> ArchiveShelf:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="shelf", action="update", object_id=shelf_id, first=section_name, second=shelf_name)
        if protected is not None:
            return protected
        shelf = await self.session.get(ArchiveShelf, shelf_id, with_for_update=True)
        if shelf is None:
            raise LookupError("Архивная полка не найдена")
        section_name, shelf_name = section_name.strip(), shelf_name.strip()
        if not section_name or not shelf_name:
            raise ValueError("Секция и номер полки обязательны")
        before = {"section_name": shelf.section_name, "shelf_name": shelf.shelf_name}
        shelf.section_name, shelf.shelf_name = section_name, shelf_name
        await self.session.flush()
        await self._audit_admin_change("admin.shelf_updated", "archive_shelf", shelf.id, actor_id, {"before": before, "after": {"section_name": shelf.section_name, "shelf_name": shelf.shelf_name}})
        return shelf

    async def set_shelf_active(
        self, shelf_id: uuid.UUID, active: bool, actor_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> ArchiveShelf:
        protected = await self._protected_directory(actor_id=actor_id, command_id=command_id, kind="shelf", action="active", object_id=shelf_id, active=active)
        if protected is not None:
            return protected
        shelf = await self.session.get(ArchiveShelf, shelf_id, with_for_update=True)
        if shelf is None:
            raise LookupError("Архивная полка не найдена")
        if not active:
            box_placements = await self.session.scalar(
                select(func.count()).select_from(BoxPlacement).where(
                    BoxPlacement.shelf_id == shelf.id,
                    BoxPlacement.removed_at.is_(None),
                )
            )
            card_placements = await self.session.scalar(
                select(func.count()).select_from(CardPlacement).where(
                    CardPlacement.shelf_id == shelf.id,
                    CardPlacement.removed_at.is_(None),
                )
            )
            if box_placements or card_placements:
                raise ValueError("Сначала снимите все коробки и карты с этой полки")
        previous_active = shelf.is_active
        shelf.is_active = active
        await self.session.flush()
        if previous_active != active:
            event = "admin.shelf_activated" if active else "admin.shelf_deactivated"
            await self._audit_admin_change(event, "archive_shelf", shelf.id, actor_id, {"section_name": shelf.section_name, "shelf_name": shelf.shelf_name, "is_active": active})
        return shelf

    async def list_users(self) -> list[User]:
        result = await self.session.execute(
            select(User).order_by(User.username)
        )
        return list(result.scalars().all())

    async def _protected_user(self, *, actor_id, action, full_name, role, branch_id,
                              user_id=None, username=None, password_hash=None,
                              is_active=None, admin_confirmed=False, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_user_admin(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean)') IS NOT NULL"
        )):
            return None
        params = {"actor": actor_id, "action": action, "target": user_id, "username": username,
            "name": full_name, "role": role, "branch": branch_id, "hash": password_hash,
            "active": is_active, "confirmed": admin_confirmed}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_user_admin_command(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean,uuid,uuid)') IS NOT NULL")):
            from types import SimpleNamespace
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_user_admin_command(:actor,:action,:target,:username,:name,:role,:branch,:hash,:active,:confirmed,:key,:key)"), {**params, "key": key})
            row = SimpleNamespace(result_code="ok" if result["result_code"] == "success" else result["result_code"], user_id=uuid.UUID(result["result_payload"]["user_id"]) if result["result_code"] == "success" else None)
        else:
            row = (await self.session.execute(text("SELECT * FROM public.medarchive_user_admin(:actor,:action,:target,:username,:name,:role,:branch,:hash,:active,:confirmed)"), params)).one()
        if row.result_code == "missing":
            raise LookupError("Пользователь не найден")
        if row.result_code != "ok":
            raise ValueError({
                "scope": "Требуется действующий администратор",
                "fields": "Проверьте логин, ФИО, роль и филиал",
                "confirm": "Подтвердите назначение или активацию администратора действующим паролем",
                "duplicate": "Пользователь с таким логином уже существует",
                "self": "Администратор не может изменять собственную учётную запись через администрирование",
                "last": "Нельзя отключить или лишить роли последнего активного администратора",
                "branch": "Выберите действующий филиал",
            }.get(row.result_code, "Операция недоступна"))
        return await self.session.get(User, row.user_id, populate_existing=True)

    async def create_user(
        self, *, username: str, full_name: str, password_hash: str,
        role: str, branch_id: uuid.UUID | None, actor_id: uuid.UUID | None = None,
        admin_confirmed: bool = False, command_id: uuid.UUID | None = None) -> User:
        protected = await self._protected_user(actor_id=actor_id, command_id=command_id, action="create", username=username,
            full_name=full_name, role=role, branch_id=branch_id, password_hash=password_hash,
            admin_confirmed=admin_confirmed)
        if protected is not None:
            return protected
        await self.session.execute(text("SELECT pg_advisory_xact_lock(741928363)"))
        if role == "admin" and not admin_confirmed:
            raise ValueError("Подтвердите назначение роли администратора действующим паролем")
        username, full_name = username.strip().lower(), full_name.strip()
        self._validate_user_fields(username, full_name, role, branch_id)
        if await self.users.get_by_username(username):
            raise ValueError("Пользователь с таким логином уже существует")
        if role == "branch":
            branch = await self.session.get(Branch, branch_id, with_for_update=True)
            if branch is None or not branch.is_active:
                raise ValueError("Выберите действующий филиал")
        user = await self.users.create(
            username=username, full_name=full_name, password_hash=password_hash,
            role=role, branch_id=branch_id,
        )
        if role == "admin":
            user.is_active = False
            await self.session.flush()
        await self._audit_admin_change("admin.user_created", "user", user.id, actor_id, {"username": user.username, "full_name": user.full_name, "role": user.role, "branch_id": str(user.branch_id) if user.branch_id else None, "is_active": user.is_active})
        return user

    async def update_user(
        self, user_id: uuid.UUID, *, full_name: str, role: str,
        branch_id: uuid.UUID | None, password_hash: str | None = None,
        is_active: bool | None = None, actor_id: uuid.UUID | None = None,
        admin_confirmed: bool = False, command_id: uuid.UUID | None = None) -> User:
        # Acquire the shared user-mutation lock before any row lock. This gives
        # concurrent administrator role changes a consistent lock order and
        # prevents deadlocks while checking that one active admin remains.
        protected = await self._protected_user(actor_id=actor_id, command_id=command_id, action="update", user_id=user_id,
            full_name=full_name, role=role, branch_id=branch_id, password_hash=password_hash,
            is_active=is_active, admin_confirmed=admin_confirmed)
        if protected is not None:
            return protected
        await self.session.execute(text("SELECT pg_advisory_xact_lock(741928363)"))
        user = await self.session.get(User, user_id, with_for_update=True)
        if user is None:
            raise LookupError("Пользователь не найден")
        if actor_id == user_id and (
            full_name.strip() != user.full_name
            or role != user.role
            or branch_id != user.branch_id
            or (is_active is not None and is_active != user.is_active)
            or password_hash is not None
        ):
            raise ValueError("Администратор не может изменять собственную учётную запись через администрирование")
        before = {"full_name": user.full_name, "role": user.role, "branch_id": str(user.branch_id) if user.branch_id else None, "is_active": user.is_active}
        full_name = full_name.strip()
        self._validate_user_fields(user.username, full_name, role, branch_id)
        if role == "branch":
            branch = await self.session.get(Branch, branch_id, with_for_update=True)
            if branch is None or not branch.is_active:
                raise ValueError("Выберите действующий филиал")
        next_active = user.is_active if is_active is None else is_active
        if role == "admin" and (user.role != "admin" or (next_active and not user.is_active)) and not admin_confirmed:
            raise ValueError("Подтвердите назначение или активацию администратора действующим паролем")
        if user.role == "admin" and user.is_active and (
            role != "admin" or not next_active
        ):
            await self._ensure_another_active_admin(user.id)
        if (
            role != user.role
            or branch_id != user.branch_id
            or next_active != user.is_active
            or password_hash is not None
        ):
            user.session_version += 1
        user.full_name, user.role, user.branch_id = full_name, role, branch_id
        user.is_active = next_active
        if password_hash:
            user.password_hash = password_hash
        await self.session.flush()
        after = {"full_name": user.full_name, "role": user.role, "branch_id": str(user.branch_id) if user.branch_id else None, "is_active": user.is_active}
        if before != after or password_hash is not None:
            await self._audit_admin_change("admin.user_updated", "user", user.id, actor_id, {"username": user.username, "before": before, "after": after, "password_changed": password_hash is not None})
        if before["role"] != role:
            await self._audit_admin_change("admin.user_role_changed", "user", user.id, actor_id, {"before": {"role": before["role"]}, "after": {"role": role}})
        return user

    async def list_user_permissions(self) -> dict[uuid.UUID, list[str]]:
        rows = await self.session.execute(
            select(UserPermission.user_id, UserPermission.permission_code)
            .order_by(UserPermission.permission_code)
        )
        result = {}
        for user_id, code in rows:
            result.setdefault(user_id, []).append(code)
        return result

    async def set_card_correct(
        self, user_id: uuid.UUID, *, enabled: bool, actor_id: uuid.UUID
    ) -> bool:
        return await self.set_permission(user_id, code="card_correct", enabled=enabled, actor_id=actor_id)

    async def set_permission(
        self, user_id: uuid.UUID, *, code: str, enabled: bool, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> bool:
        if await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_set_permission(uuid,uuid,text,boolean)') IS NOT NULL"
        )):
            params = {"actor": actor_id, "target": user_id, "code": code, "enabled": enabled}
            if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_set_permission_command(uuid,uuid,text,boolean,uuid,uuid)') IS NOT NULL")):
                key = command_id or uuid.uuid4()
                envelope = await self.session.scalar(text("SELECT public.medarchive_set_permission_command(:actor,:target,:code,:enabled,:key,:key)"), {**params,"key":key})
                result = "ok" if envelope["result_code"] == "success" else envelope["result_code"]
            else:
                result = await self.session.scalar(text("SELECT public.medarchive_set_permission(:actor,:target,:code,:enabled)"),params)
            if result == "ok":
                loaded = self.session.identity_map.get(self.session.identity_key(User, user_id))
                if loaded is not None:
                    await self.session.refresh(loaded)
                return enabled
            if result == "missing":
                raise LookupError("Пользователь не найден")
            errors = {
                "invalid_code": "Неизвестное полномочие",
                "self": "Нельзя изменять собственные полномочия",
                "forbidden": "Требуется действующий администратор",
                "inactive": "Полномочие доступно только активной учётной записи",
                "dashboard_role": "Полномочие доступно сотрудникам ЦО и архива",
                "writeoff_role": "Полномочие доступно только сотрудникам архива",
            }
            raise ValueError(errors.get(result, "Изменение полномочия отклонено"))
        if await self.session.scalar(text(
            "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
        )):
            raise RuntimeError("I10 permission command migration is required")
        if code not in {"card_correct", "dashboard_view", "card_writeoff_execute"}:
            raise ValueError("Неизвестное полномочие")
        if actor_id == user_id:
            raise ValueError("Нельзя изменять собственные полномочия")
        await self.session.execute(text("SELECT pg_advisory_xact_lock(741928363)"))
        actor = await self.session.get(User, actor_id, with_for_update=True)
        if actor is None or not actor.is_active or actor.role != "admin":
            raise ValueError("Требуется действующий администратор")
        user = await self.session.get(User, user_id, with_for_update=True)
        if user is None:
            raise LookupError("Пользователь не найден")
        if not user.is_active or user.role not in VALID_ROLES:
            raise ValueError("Полномочие доступно только активной учётной записи")
        if code == "dashboard_view" and user.role not in {"central_office", "archive"}:
            raise ValueError("Полномочие доступно сотрудникам ЦО и архива")
        if code == "card_writeoff_execute" and enabled and user.role != "archive":
            raise ValueError("Полномочие доступно только сотрудникам архива")
        key = (user_id, code)
        grant = await self.session.get(UserPermission, key)
        if enabled == (grant is not None):
            return enabled
        if enabled:
            self.session.add(UserPermission(
                user_id=user_id, permission_code=code, granted_by=actor_id,
            ))
        else:
            await self.session.delete(grant)
        self.session.add(AdminSecurityAudit(
            event_type="admin.permission_granted" if enabled else "admin.permission_revoked",
            actor_user_id=actor_id, target_user_id=user_id,
            payload={"permission_code": code},
        ))
        user.session_version += 1
        await self.session.flush()
        return enabled

    async def _ensure_another_active_admin(self, excluded_id: uuid.UUID) -> None:
        admins = await self.session.execute(
            select(User.id).where(
                User.role == "admin", User.is_active.is_(True)
            ).with_for_update()
        )
        if len([admin_id for admin_id in admins.scalars() if admin_id != excluded_id]) == 0:
            raise ValueError("Нельзя отключить или лишить роли последнего активного администратора")

    @staticmethod
    def _validate_user_fields(
        username: str, full_name: str, role: str, branch_id: uuid.UUID | None
    ) -> None:
        if not username or not full_name:
            raise ValueError("Логин и ФИО обязательны")
        if role not in VALID_ROLES:
            raise ValueError("Недопустимая роль")
        if (role == "branch") != (branch_id is not None):
            raise ValueError("Для роли филиала обязателен филиал; для остальных ролей филиал не задаётся")
