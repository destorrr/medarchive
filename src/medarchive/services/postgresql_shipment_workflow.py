"""Transactional shipment workflow for the PostgreSQL target model.

The caller owns the transaction (Database.transaction()). Repositories and this
workflow never commit independently.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    ArchiveRequest,
    Box,
    BoxCardMembership,
    BoxCycle,
    BoxPlacement,
    Card,
    CardPlacement,
    Courier,
    DomainEvent,
    Location,
    Shipment,
    ShipmentBox,
    ShipmentCard,
    User,
)


from medarchive.adapters.postgresql.receipt_correction import resolve_ordinary_box_receipt_correction
from medarchive.domain.receipt_correction import ReceiptCorrectionPayload
from medarchive.services.postgresql_reservations import has_grouped_reservation, box_has_grouped_reservation, has_writeoff_request

RECEIPT_CORRECTION_REASONS = {
    "wrong_box": "Ошибочно выбрана коробка",
    "erroneous_confirmation": "Ошибочное подтверждение приёмки",
}


class ShipmentWorkflowError(ValueError):
    """A requested logistics transition violates a business rule."""


class PostgreSQLShipmentWorkflow:
    """Create, hand over and receive whole shipments atomically."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _protected_pack(self, *, actor_id, action, location_id=None, box_id=None, card_ids=None, preserve=False, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean)') IS NOT NULL"
        )):
            # Pre-cutover tests install target guards transactionally without
            # advancing the committed Alembic revision.
            revision = await self.session.scalar(text("SELECT version_num FROM public.alembic_version"))
            if revision not in ("0024i_archive_repack",):
                if await self._target_box_manifest():
                    raise RuntimeError("I10 packing command migration is required")
            return None
        params = {"actor": actor_id, "location": location_id, "box": box_id,
                  "cards": list(card_ids or []), "action": action, "preserve": preserve}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_pack_command(:actor,:location,:box,CAST(:cards AS uuid[]),:action,:preserve,:key,:key)"), {**params,"key":key})
            code = result["result_code"]
            if code == "success":
                return uuid.UUID(result["result_payload"]["box_id"])
        else:
            row = (await self.session.execute(text("SELECT * FROM public.medarchive_pack(:actor,:location,:box,CAST(:cards AS uuid[]),:action,:preserve)"),params)).one()
            code = row.result_code
            if code == "ok":
                return row.box_id
        errors = {
            "actor": "Пользователь не найден или неактивен",
            "selection": "Одна и та же карта указана в коробке несколько раз",
            "box": "Коробка не найдена или недоступна",
            "location": "Место хранения не найдено или неактивно",
            "scope": "Недостаточно прав для операции в этом месте",
            "shelf": "Сначала снимите коробку с архивной полки",
            "box_manifest": "Коробка уже включена в активное отправление",
            "card": "Карта не найдена в месте хранения коробки или недоступна",
            "external": ("Карта передана во внешнюю организацию и недоступна для внутреннего перемещения"
                         if action == "create" else "Карта не найдена в месте хранения коробки или недоступна"),
            "writeoff": "На карту есть незавершённый запрос на списание",
            "reserved": "На карту есть незавершённая заявка",
            "membership": "Карта уже находится в активной коробке",
            "card_shelf": "Сначала снимите карту с архивной полки",
            "card_manifest": "Карта уже включена в активное отправление",
            "cycle": "У коробки нет открытого цикла",
            "not_member": "Карта не числится в этой коробке",
        }
        raise ShipmentWorkflowError(errors.get(code, "Операция отклонена"))

    async def create_box(
        self,
        *,
        location_id: uuid.UUID,
        actor_id: uuid.UUID,
        card_ids: list[uuid.UUID] | None = None, command_id: uuid.UUID | None = None) -> Box:
        """Create a box and its first cycle; archive boxes must be request-backed."""
        protected = await self._protected_pack(actor_id=actor_id, action="create", location_id=location_id, card_ids=card_ids, command_id=command_id)
        if protected is not None:
            return await self.session.get(Box, protected, populate_existing=True)
        actor = await self._active_user(actor_id)
        location = await self._location(location_id)
        await self._authorize_location(actor, location)
        selected_ids = list(card_ids or [])
        if len(selected_ids) != len(set(selected_ids)):
            raise ShipmentWorkflowError("Одна и та же карта указана в коробке несколько раз")
        cards: list[Card] = []
        for card_id in selected_ids:
            card = await self.session.scalar(
                select(Card).where(Card.id == card_id).with_for_update()
            )
            if card is not None and card.custody_status != "available":
                raise ShipmentWorkflowError(
                    "Карта передана во внешнюю организацию и недоступна для внутреннего перемещения"
                )
            if (
                card is None or card.status != "active"
                or card.current_location_id != location.id
                or card.current_shipment_id is not None
            ):
                raise ShipmentWorkflowError("Карта не найдена в указанном месте или недоступна")
            if await has_writeoff_request(self.session, card.id):
                raise ShipmentWorkflowError("На карту есть незавершённый запрос на списание")
            if await has_grouped_reservation(self.session, card.id):
                raise ShipmentWorkflowError("На карту есть незавершённая заявка")
            if await self._active_membership(card.id) is not None:
                raise ShipmentWorkflowError("Карта уже находится в другой активной коробке")
            if await self._active_card_placement(card.id):
                raise ShipmentWorkflowError("Сначала снимите карту с архивной полки")
            if await self._has_active_manifest_card(card.id):
                raise ShipmentWorkflowError("Карта уже включена в активное отправление")
            cards.append(card)

        box = Box(
            box_number=f"BX-{uuid.uuid4().hex[:16].upper()}",
            current_location_id=location.id,
            status="active",
            created_by=actor.id,
        )
        self.session.add(box)
        await self.session.flush()
        cycle = BoxCycle(box_id=box.id, cycle_number=1, started_by=actor.id)
        self.session.add(cycle)
        await self.session.flush()
        for card in cards:
            self.session.add(BoxCardMembership(
                box_cycle_id=cycle.id, card_id=card.id, added_by=actor.id,
            ))
        await self.session.flush()
        await self._event("box.created", "box", box.id, actor.id, {
            "box_number": box.box_number,
            "location_id": str(location.id),
            "initial_card_ids": [str(card.id) for card in cards],
        })
        for card in cards:
            await self._event("card.added_to_box", "card", card.id, actor.id, {
                "box_id": str(box.id), "location_id": str(location.id),
            })
        return box

    async def write_off_box(self, *, box_id: uuid.UUID, actor_id: uuid.UUID,
                            command_id: uuid.UUID | None = None,
                            correlation_id: uuid.UUID | None = None) -> Box:
        """Write off an empty, stationary box while preserving its lifecycle history."""
        if await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_box_writeoff(uuid,uuid,uuid,uuid)') IS NOT NULL"
        )):
            command_id = command_id or uuid.uuid4()
            result = await self.session.scalar(text(
                "SELECT public.medarchive_box_writeoff(:actor,:box,:command,:correlation)"
            ), {"actor":actor_id,"box":box_id,"command":command_id,
                "correlation":correlation_id or command_id})
            if result["result_code"] != "success":
                raise ShipmentWorkflowError("Коробка недоступна для списания")
            return await self.session.get(Box, box_id, populate_existing=True)
        actor = await self._active_user(actor_id)
        box = await self.session.scalar(select(Box).where(Box.id == box_id).with_for_update())
        if box is None or box.status != "active":
            raise ShipmentWorkflowError("Активная коробка не найдена или уже списана")
        if box.current_location_id is None or box.current_shipment_id is not None:
            raise ShipmentWorkflowError("Нельзя списать коробку, находящуюся в пути")
        location = await self._location(box.current_location_id)
        await self._authorize_location(actor, location)
        if await self._has_active_manifest_box(box.id):
            raise ShipmentWorkflowError("Нельзя списать коробку, включённую в активное отправление")
        cycle = await self.session.scalar(select(BoxCycle).where(
            BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None)
        ).with_for_update())
        membership_query = (
            select(BoxCardMembership.id)
            .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
            .where(
                BoxCycle.box_id == box.id,
                BoxCardMembership.removed_at.is_(None),
            )
            .limit(1)
        )
        if await self.session.scalar(membership_query) is not None:
            raise ShipmentWorkflowError("Списать можно только пустую коробку")
        placement = await self.session.scalar(select(BoxPlacement).where(
            BoxPlacement.box_id == box.id, BoxPlacement.removed_at.is_(None)
        ).with_for_update())
        if placement is not None:
            raise ShipmentWorkflowError("Сначала снимите коробку с архивной полки")
        now = datetime.now(timezone.utc)
        if cycle is not None:
            cycle.ended_at = now
            cycle.ended_by = actor.id
        box.status = "written_off"
        box.updated_at = now
        await self.session.flush()
        await self._event("box.written_off", "box", box.id, actor.id, {
            "box_number": box.box_number, "location_id": str(location.id),
            "cycle_id": str(cycle.id) if cycle is not None else None,
            "cycle_number": cycle.cycle_number if cycle is not None else None,
        })
        return box

    async def add_card_to_box(
        self, *, box_id: uuid.UUID, card_id: uuid.UUID, actor_id: uuid.UUID,
        grouped_request_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> None:
        if grouped_request_id is None:
            protected = await self._protected_pack(actor_id=actor_id, action="add", box_id=box_id, card_ids=[card_id], command_id=command_id)
            if protected is not None:
                return
        actor = await self._active_user(actor_id)
        box = await self.session.scalar(
            select(Box).where(Box.id == box_id).with_for_update()
        )
        if box is None or box.status != "active" or box.current_location_id is None:
            raise ShipmentWorkflowError("Коробка не найдена или не находится в постоянной локации")
        location = await self._location(box.current_location_id)
        await self._authorize_location(actor, location)
        placement = await self.session.scalar(select(BoxPlacement.id).where(
            BoxPlacement.box_id == box.id, BoxPlacement.removed_at.is_(None)
        ).limit(1))
        if placement is not None and location.kind != "archive":
            raise ShipmentWorkflowError("Сначала снимите коробку с архивной полки")
        if await self._has_active_manifest_box(box.id):
            raise ShipmentWorkflowError("Коробка уже включена в активное отправление")
        card = await self.session.scalar(
            select(Card).where(Card.id == card_id).with_for_update()
        )
        if (
            card is None or card.status != "active" or card.custody_status != "available"
            or card.current_location_id != location.id
            or card.current_shipment_id is not None
        ):
            raise ShipmentWorkflowError("Карта не найдена в месте хранения коробки или недоступна")
        if await has_writeoff_request(self.session, card.id):
            raise ShipmentWorkflowError("На карту есть незавершённый запрос на списание")
        if await has_grouped_reservation(self.session, card.id, grouped_request_id):
            raise ShipmentWorkflowError("На карту есть незавершённая заявка")
        if await self._active_membership(card.id) is not None:
            raise ShipmentWorkflowError("Карта уже находится в активной коробке")
        if await self._active_card_placement(card.id):
            raise ShipmentWorkflowError("Сначала снимите карту с архивной полки")
        if await self._has_active_manifest_card(card.id):
            raise ShipmentWorkflowError("Карта уже включена в активное отправление")
        # Archive staff may repack cards for internal storage. The separate
        # archive -> central-office route is kept unboxed by add_box(),
        # hand_over(), and PostgreSQL manifest guards.
        cycle = await self.session.scalar(
            select(BoxCycle)
            .where(BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None))
            .with_for_update()
        )
        if cycle is None:
            last_number = await self.session.scalar(
                select(func.max(BoxCycle.cycle_number)).where(BoxCycle.box_id == box.id)
            )
            cycle = BoxCycle(
                box_id=box.id, cycle_number=(last_number or 0) + 1,
                started_by=actor.id,
            )
            self.session.add(cycle)
            await self.session.flush()
            await self._event("box.cycle_started", "box", box.id, actor.id, {
                "cycle_id": str(cycle.id), "cycle_number": cycle.cycle_number,
            })
        self.session.add(BoxCardMembership(
            box_cycle_id=cycle.id, card_id=card.id, added_by=actor.id,
        ))
        await self.session.flush()
        await self._event("card.added_to_box", "card", card.id, actor.id, {
            "box_id": str(box.id), "location_id": str(location.id),
        })

    async def remove_card_from_box(
        self, *, box_id: uuid.UUID, card_id: uuid.UUID, actor_id: uuid.UUID,
        preserve_archive_placement: bool = False,
        grouped_request_id: uuid.UUID | None = None, command_id: uuid.UUID | None = None) -> None:
        """Remove a card from the current box cycle without deleting history."""
        if grouped_request_id is None:
            protected = await self._protected_pack(actor_id=actor_id, action="remove", box_id=box_id, card_ids=[card_id], preserve=preserve_archive_placement, command_id=command_id)
            if protected is not None:
                return
        actor = await self._active_user(actor_id)
        box = await self.session.scalar(
            select(Box).where(Box.id == box_id).with_for_update()
        )
        if box is None or box.status != "active" or box.current_location_id is None:
            raise ShipmentWorkflowError("Коробка не найдена или недоступна")
        location = await self._location(box.current_location_id)
        await self._authorize_location(actor, location)
        placement = await self.session.scalar(select(BoxPlacement.id).where(
            BoxPlacement.box_id == box.id, BoxPlacement.removed_at.is_(None)
        ).limit(1))
        if placement is not None and not (preserve_archive_placement and location.kind == "archive"):
            raise ShipmentWorkflowError("Сначала снимите коробку с архивной полки")
        if await self._has_active_manifest_box(box.id):
            raise ShipmentWorkflowError("Нельзя менять состав коробки в активном отправлении")
        cycle = await self.session.scalar(
            select(BoxCycle).where(
                BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None)
            ).with_for_update()
        )
        if cycle is None:
            raise ShipmentWorkflowError("У коробки нет открытого цикла")
        membership = await self.session.scalar(
            select(BoxCardMembership).where(
                BoxCardMembership.box_cycle_id == cycle.id,
                BoxCardMembership.card_id == card_id,
                BoxCardMembership.removed_at.is_(None),
            ).with_for_update()
        )
        if membership is None:
            raise ShipmentWorkflowError("Карта не числится в этой коробке")
        card = await self.session.scalar(
            select(Card).where(Card.id == card_id).with_for_update()
        )
        if card is None or card.current_location_id != location.id or card.current_shipment_id is not None:
            raise ShipmentWorkflowError("Местонахождение карты не совпадает с коробкой")
        if await has_writeoff_request(self.session, card.id):
            raise ShipmentWorkflowError("На карту есть незавершённый запрос на списание")
        if await has_grouped_reservation(self.session, card.id, grouped_request_id):
            raise ShipmentWorkflowError("На карту есть незавершённая заявка")
        now = datetime.now(timezone.utc)
        membership.removed_at = now
        membership.removed_by = actor.id
        await self.session.flush()
        remaining = await self.session.scalar(
            select(BoxCardMembership.id).where(
                BoxCardMembership.box_cycle_id == cycle.id,
                BoxCardMembership.removed_at.is_(None),
            ).limit(1)
        )
        if remaining is None:
            cycle.ended_at = now
            cycle.ended_by = actor.id
            await self.session.flush()
            await self._event("box.cycle_closed", "box", box.id, actor.id, {
                "cycle_id": str(cycle.id), "cycle_number": cycle.cycle_number,
            })
        await self._event("card.removed_from_box", "card", card.id, actor.id, {
            "box_id": str(box.id), "location_id": str(location.id),
        })

    async def repack_archive_cards(
        self, *, source_box_id: uuid.UUID, target_box_id: uuid.UUID | None,
        card_ids: list[uuid.UUID], actor_id: uuid.UUID, command_id: uuid.UUID | None = None,
    ) -> None:
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_repack_command(uuid,uuid,uuid,uuid[],uuid,uuid)') IS NOT NULL")):
            from sqlalchemy.exc import DBAPIError
            key = command_id or uuid.uuid4()
            try:
                async with self.session.begin_nested():
                    await self.session.scalar(text("SELECT public.medarchive_repack_command(:actor,:source,:target,CAST(:cards AS uuid[]),:key,:key)"),
                        {"actor":actor_id,"source":source_box_id,"target":target_box_id,"cards":card_ids,"key":key})
            except DBAPIError as exc:
                if getattr(exc.orig, "sqlstate", None) == "P0001":
                    message = str(exc.orig)
                    reasons = {
                        "Invalid regroup selection": "Выберите карты и другую коробку назначения",
                        "Source unavailable": "Исходная коробка недоступна",
                        "Target unavailable": "Коробка назначения недоступна",
                        "Source card unavailable": "Карта недоступна для извлечения из исходной коробки",
                        "Target card unavailable": "Карту нельзя поместить в коробку назначения",
                        "Command key conflict": "Операция уже выполнена с другими параметрами",
                        "Regroup forbidden": "Недостаточно прав для перегруппировки",
                    }
                    raise ShipmentWorkflowError(next((v for k,v in reasons.items() if k in message), "Перегруппировка заблокирована")) from exc
                raise
            return
        # New target creation and all transfers share the existing savepoint.
        if target_box_id is None:
            if not card_ids or len(card_ids) != len(set(card_ids)):
                raise ShipmentWorkflowError("Выберите карты без повторов")
            async with self.session.begin_nested():
                actor = await self._active_user(actor_id)
                if actor.role != "archive":
                    raise ShipmentWorkflowError("Перегруппировка доступна сотруднику архива")
                source = await self.session.scalar(select(Box).where(
                    Box.id == source_box_id).with_for_update())
                if source is None or source.status != "active" or source.current_location_id is None or source.current_shipment_id is not None:
                    raise ShipmentWorkflowError("Коробка недоступна")
                location = await self._location(source.current_location_id)
                await self._authorize_location(actor, location)
                target = await self.create_box(location_id=location.id, actor_id=actor_id)
                await self.repack_archive_cards(source_box_id=source_box_id,
                    target_box_id=target.id, card_ids=card_ids, actor_id=actor_id)
            return
        actor = await self._active_user(actor_id)
        if actor.role != "archive" or source_box_id == target_box_id:
            raise ShipmentWorkflowError("Выберите две разные архивные коробки")
        if not card_ids or len(card_ids) != len(set(card_ids)):
            raise ShipmentWorkflowError("Выберите карты без повторов")
        async with self.session.begin_nested():
            for box_id in sorted((source_box_id, target_box_id), key=str):
                box = await self.session.scalar(select(Box).where(Box.id == box_id).with_for_update())
                if box is None or box.status != "active" or box.current_location_id is None or box.current_shipment_id is not None:
                    raise ShipmentWorkflowError("Коробка недоступна")
                location = await self._location(box.current_location_id)
                await self._authorize_location(actor, location)
            for card_id in sorted(card_ids, key=str):
                await self.session.scalar(select(Card.id).where(Card.id == card_id).with_for_update())
                if await self.session.scalar(select(ArchiveRequest.id).where(
                    ArchiveRequest.card_id == card_id,
                    ArchiveRequest.status.in_(("new", "in_progress")),
                ).limit(1)) is not None:
                    raise ShipmentWorkflowError("На карту есть незавершённая заявка")
                await self.remove_card_from_box(
                    box_id=source_box_id, card_id=card_id, actor_id=actor.id,
                    preserve_archive_placement=True,
                )
                await self.add_card_to_box(box_id=target_box_id, card_id=card_id, actor_id=actor.id)

    async def _protected_draft(self, *, actor_id, action, shipment_id=None, source=None, target=None, courier=None, boxes=None, command_id=None, correlation_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_shipment_draft(uuid,text,uuid,uuid,uuid,uuid,uuid[])') IS NOT NULL"
        )):
            if correlation_id is not None:
                raise ShipmentWorkflowError("Пакетное создание черновиков недоступно для текущей схемы.")
            revision = await self.session.scalar(text("SELECT version_num FROM public.alembic_version"))
            if revision != "0024i_archive_repack" and await self._target_box_manifest():
                raise RuntimeError("I10 shipment draft command migration is required")
            return None
        params = {"actor":actor_id,"action":action,"shipment":shipment_id,"source":source,
                  "target":target,"courier":courier,"boxes":list(boxes or [])}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_draft_command(uuid,text,uuid,uuid,uuid,uuid,uuid[],uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_shipment_draft_command(:actor,:action,:shipment,:source,:target,:courier,CAST(:boxes AS uuid[]),:key,:correlation)"),
                                               {**params, "key": key, "correlation": correlation_id or key})
            code = result["result_code"]
            if code == "success":
                if correlation_id is not None and result["correlation_id"] != str(correlation_id):
                    raise ShipmentWorkflowError("Распределение уже было сохранено с другим составом. Обновите страницу.")
                return uuid.UUID(result["result_payload"]["shipment_id"])
        else:
            if correlation_id is not None:
                raise ShipmentWorkflowError("Пакетное создание черновиков недоступно для текущей схемы.")
            row = (await self.session.execute(text("SELECT * FROM public.medarchive_shipment_draft(:actor,:action,:shipment,:source,:target,:courier,CAST(:boxes AS uuid[]))"),params)).one()
            code = row.result_code
            if code == "ok":
                return row.shipment_id
        errors = {
            "idempotency_key_reused":"Распределение уже было сохранено с другим составом. Обновите страницу.",
            "actor":"Пользователь не найден или неактивен",
            "draft":"Черновик отправления не найден или уже передан курьеру",
            "author":"Операция доступна только автору черновика",
            "location":"Место хранения не найдено или неактивно",
            "route":"Такой маршрут отправления не разрешён",
            "scope":"Недостаточно прав для операции в этом месте",
            "courier":"Курьер не найден или неактивен",
            "selection":"Выберите хотя бы одну коробку",
            "box":"Коробка не находится в месте отправления",
            "shelf":"Сначала снимите коробку с архивной полки",
            "manifest":"Коробка уже включена в другое активное отправление",
            "empty":"Нельзя добавить пустую коробку в отправление",
            "card":"Коробка содержит недоступную карту или карту с незавершённой заявкой",
        }
        raise ShipmentWorkflowError(errors.get(code,"Операция отклонена"))

    async def create_draft(
        self,
        *,
        from_location_id: uuid.UUID,
        to_location_id: uuid.UUID,
        courier_id: uuid.UUID,
        issued_by: uuid.UUID, command_id: uuid.UUID | None = None,
        correlation_id: uuid.UUID | None = None,
    ) -> Shipment:
        protected = await self._protected_draft(actor_id=issued_by,action="create",source=from_location_id,target=to_location_id,courier=courier_id, command_id=command_id, correlation_id=correlation_id)
        if protected is not None:
            return await self.session.get(Shipment,protected,populate_existing=True)
        actor = await self._active_user(issued_by)
        source, target = await self._locations(from_location_id, to_location_id)
        if source.id == target.id:
            raise ShipmentWorkflowError("Отправитель и получатель должны различаться")
        allowed_routes = {
            ("branch", "central_office"),
            ("branch", "archive"),
            ("central_office", "branch"),
            ("central_office", "archive"),
            ("archive", "central_office"),
        }
        if await self._target_box_manifest():
            allowed_routes = {("branch", "archive"), ("central_office", "archive")}
        if (source.kind, target.kind) not in allowed_routes:
            raise ShipmentWorkflowError("Такой маршрут отправления не разрешён")
        await self._authorize_location(actor, source)
        courier = await self.session.scalar(
            select(Courier).where(Courier.id == courier_id).with_for_update()
        )
        if courier is None or not courier.is_active:
            raise ShipmentWorkflowError("Курьер не найден или неактивен")

        shipment = Shipment(
            from_location_id=source.id,
            to_location_id=target.id,
            courier_id=courier.id,
            issued_by=actor.id,
            status="draft",
        )
        self.session.add(shipment)
        await self.session.flush()
        await self._event("shipment.created", "shipment", shipment.id, actor.id, {
            "from_location_id": str(source.id),
            "to_location_id": str(target.id),
            "courier_id": str(courier.id),
            "courier_full_name": courier.full_name,
        })
        return shipment

    async def create_box_drafts(
        self, *, from_location_id: uuid.UUID, to_location_id: uuid.UUID,
        actor_id: uuid.UUID, assignments: list[tuple[uuid.UUID, uuid.UUID]],
        command_id: uuid.UUID,
    ) -> list[Shipment]:
        """Create and reserve every courier manifest in the same transaction."""
        if not assignments:
            raise ShipmentWorkflowError("Назначьте курьера хотя бы одной коробке.")
        if len({box_id for box_id, _ in assignments}) != len(assignments):
            raise ShipmentWorkflowError("Назначьте каждой коробке только одного курьера.")
        groups: dict[uuid.UUID, list[uuid.UUID]] = {}
        for box_id, courier_id in sorted(assignments):
            groups.setdefault(courier_id, []).append(box_id)

        # Slot keys survive replays. The returned correlation binds the first
        # protected command to the entire batch, including any later groups.
        payload = json.dumps([str(from_location_id), str(to_location_id),
                              [(str(box), str(courier)) for box, courier in sorted(assignments)]])
        correlation_id = uuid.uuid5(command_id, payload)
        drafts = []
        async with self.session.begin_nested():
            for index, (courier_id, box_ids) in enumerate(sorted(groups.items())):
                draft = await self.create_draft(
                    from_location_id=from_location_id, to_location_id=to_location_id,
                    courier_id=courier_id, issued_by=actor_id, correlation_id=correlation_id,
                    command_id=uuid.uuid5(command_id, f"box-draft-batch:{index}:create"),
                )
                await self.edit_box_draft(
                    shipment_id=draft.id, actor_id=actor_id, box_ids=box_ids, courier_id=courier_id,
                    command_id=uuid.uuid5(command_id, f"box-draft-batch:{index}:manifest"),
                )
                drafts.append(draft)
        return drafts

    async def edit_box_draft(
        self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID,
        box_ids: list[uuid.UUID], courier_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        protected = await self._protected_draft(actor_id=actor_id,action="edit",shipment_id=shipment_id,courier=courier_id,boxes=box_ids, command_id=command_id)
        if protected is not None:
            return await self.session.get(Shipment,protected,populate_existing=True)
        shipment, actor = await self._draft_and_actor(shipment_id, actor_id)
        source, target = await self._locations(shipment.from_location_id, shipment.to_location_id)
        await self._authorize_location(actor, source)
        if source.kind not in ("branch", "central_office") or target.kind != "archive":
            raise ShipmentWorkflowError("Недопустимый маршрут коробочного отправления")
        selected = set(box_ids)
        if not selected:
            raise ShipmentWorkflowError("Выберите хотя бы одну коробку")
        if courier_id != shipment.courier_id:
            courier = await self.session.scalar(select(Courier).where(
                Courier.id == courier_id, Courier.is_active.is_(True)
            ).with_for_update())
            if courier is None:
                raise ShipmentWorkflowError("Курьер не найден или неактивен")
            shipment.courier_id = courier.id
        rows = list((await self.session.scalars(select(ShipmentBox).where(
            ShipmentBox.shipment_id == shipment.id
        ))).all())
        existing = {row.box_id for row in rows}
        for row in rows:
            if row.box_id not in selected:
                await self.session.delete(row)
        await self.session.flush()
        for box_id in sorted(selected - existing):
            await self.add_box(shipment_id=shipment.id, box_id=box_id, actor_id=actor.id)
        return shipment

    async def cancel_draft(self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        protected = await self._protected_draft(actor_id=actor_id,action="cancel",shipment_id=shipment_id, command_id=command_id)
        if protected is not None:
            return await self.session.get(Shipment,protected,populate_existing=True)
        shipment, actor = await self._draft_and_actor(shipment_id, actor_id)
        await self._authorize_location(actor, await self._location(shipment.from_location_id))
        shipment.status = "cancelled"
        shipment.cancelled_at = datetime.now(timezone.utc)
        shipment.cancelled_by = actor.id
        await self.session.flush()
        await self._event("shipment.cancelled", "shipment", shipment.id, actor.id, {})
        return shipment

    async def add_box(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        protected = await self._protected_draft(actor_id=actor_id,action="add",shipment_id=shipment_id,boxes=[box_id], command_id=command_id)
        if protected is not None:
            return
        shipment, actor = await self._draft_and_actor(shipment_id, actor_id)
        source, target = await self._locations(
            shipment.from_location_id, shipment.to_location_id
        )
        await self._authorize_location(actor, source)
        if source.kind == "archive" and target.kind == "central_office":
            raise ShipmentWorkflowError("По заявкам ЦО архив отправляет только отдельные карты, без коробок")
        box = await self.session.scalar(
            select(Box).where(Box.id == box_id).with_for_update()
        )
        if box is None or box.status != "active":
            raise ShipmentWorkflowError("Коробка не найдена или недоступна для отправки")
        if box.current_location_id != shipment.from_location_id or box.current_shipment_id is not None:
            raise ShipmentWorkflowError("Коробка не находится в месте отправления")
        if await self._active_box_placement(box.id):
            raise ShipmentWorkflowError("Сначала снимите коробку с архивной полки")
        existing = await self.session.scalar(
            select(ShipmentBox)
            .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
            .where(
                ShipmentBox.box_id == box_id,
                Shipment.status.in_(("draft", "in_transit", "exception")),
            )
        )
        if existing is not None:
            raise ShipmentWorkflowError("Коробка уже включена в другое активное отправление")
        cycle = await self.session.scalar(
            select(BoxCycle).where(BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None))
        )
        if cycle is None:
            raise ShipmentWorkflowError("У коробки нет открытого цикла")
        members = list((await self.session.scalars(
            select(BoxCardMembership).where(
                BoxCardMembership.box_cycle_id == cycle.id,
                BoxCardMembership.removed_at.is_(None),
            )
        )).all())
        if not members:
            raise ShipmentWorkflowError("Нельзя добавить пустую коробку в отправление")
        member_ids = [member.card_id for member in members]
        if await box_has_grouped_reservation(self.session, box.id):
            raise ShipmentWorkflowError("Коробка содержит карту с незавершённой заявкой")
        already_added = await self.session.scalar(
            select(ShipmentCard.card_id)
            .join(Shipment, Shipment.id == ShipmentCard.shipment_id)
            .where(
                ShipmentCard.card_id.in_(member_ids),
                Shipment.status.in_(("draft", "in_transit")),
            )
            .limit(1)
        )
        if already_added is not None:
            raise ShipmentWorkflowError("Карта из коробки уже включена в другое активное отправление")
        self.session.add(ShipmentBox(shipment_id=shipment.id, box_id=box.id))
        await self.session.flush()

    async def add_standalone_card(
        self, *, shipment_id: uuid.UUID, card_id: uuid.UUID, actor_id: uuid.UUID
    ) -> None:
        shipment, actor = await self._draft_and_actor(shipment_id, actor_id)
        await self._authorize_location(actor, await self._location(shipment.from_location_id))
        card = await self.session.scalar(
            select(Card).where(Card.id == card_id).with_for_update()
        )
        if card is not None and card.custody_status != "available":
            raise ShipmentWorkflowError(
                "Карта передана во внешнюю организацию и недоступна для внутреннего перемещения"
            )
        if card is None or card.status != "active":
            raise ShipmentWorkflowError("Карта не найдена или недоступна для отправки")
        if card.current_location_id != shipment.from_location_id or card.current_shipment_id is not None:
            raise ShipmentWorkflowError("Карта не находится в месте отправления")
        if await has_writeoff_request(self.session, card.id):
            raise ShipmentWorkflowError("На карту есть незавершённый запрос на списание")
        membership = await self._active_membership(card.id)
        if membership is not None:
            raise ShipmentWorkflowError("Карта находится в коробке; отправьте коробку целиком")
        if await self._active_card_placement(card.id):
            raise ShipmentWorkflowError("Сначала снимите карту с архивной полки")
        existing = await self.session.scalar(
            select(ShipmentCard)
            .join(Shipment, Shipment.id == ShipmentCard.shipment_id)
            .where(
                ShipmentCard.card_id == card.id,
                Shipment.status.in_(("draft", "in_transit")),
            )
        )
        if existing is not None:
            raise ShipmentWorkflowError("Карта уже включена в другое активное отправление")
        self.session.add(ShipmentCard(shipment_id=shipment.id, card_id=card.id, box_id=None))
        await self.session.flush()

    async def _protected_transport(self, *, shipment_id, actor_id, action, box_id=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_shipment_transport(uuid,text,uuid,uuid)') IS NOT NULL"
        )):
            return None
        params = {"actor":actor_id,"action":action,"ship":shipment_id,"box":box_id}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_transport_command(uuid,text,uuid,uuid,uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_shipment_transport_command(:actor,:action,:ship,:box,:key,:key)"),{**params,"key":key})
            code = "ok" if result["result_code"] == "success" else result["result_code"]
        else:
            code = await self.session.scalar(text("SELECT public.medarchive_shipment_transport(:actor,:action,:ship,:box)"),params)
        if code != "ok":
            raise ShipmentWorkflowError({
                "actor": "Пользователь не найден или неактивен",
                "scope": "Недостаточно прав для операции в этом месте",
                "author": "Операция доступна только автору черновика",
                "draft": "Черновик отправления не найден или уже передан курьеру",
                "box": "Коробка изменила местонахождение или недоступна",
                "empty": "Нельзя отправить пустую коробку",
                "card": "Карта в коробке изменила местонахождение или недоступна",
                "shelf": "Нельзя отправить коробку, пока она размещена на архивной полке",
                "manifest": "Коробка не входит в отправление",
                "missing": "Сначала снимите отметку «Не поступила».",
                "location": "Место хранения не найдено или неактивно",
            }.get(code, "Отправление недоступно для операции"))
        shipment = await self.session.get(Shipment, shipment_id, populate_existing=True)
        for obj in list(self.session.identity_map.values()):
            if isinstance(obj, (Box, Card, ShipmentBox)):
                await self.session.refresh(obj)
        return shipment

    async def hand_over(self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        protected = await self._protected_transport(shipment_id=shipment_id, actor_id=actor_id, action="handover", command_id=command_id)
        if protected is not None:
            return protected
        shipment, actor = await self._draft_and_actor(shipment_id, actor_id)
        source, target = await self._locations(
            shipment.from_location_id, shipment.to_location_id
        )
        await self._authorize_location(actor, source)

        boxes = list((await self.session.scalars(
            select(Box)
            .join(ShipmentBox, ShipmentBox.box_id == Box.id)
            .where(ShipmentBox.shipment_id == shipment.id)
            .order_by(Box.id)
            .with_for_update()
        )).all())
        standalone_rows = list((await self.session.scalars(
            select(ShipmentCard)
            .where(ShipmentCard.shipment_id == shipment.id, ShipmentCard.box_id.is_(None))
        )).all())
        if not boxes and not standalone_rows:
            raise ShipmentWorkflowError("Нельзя отправить пустое отправление")
        target = await self._location(shipment.to_location_id)
        if source.kind == "archive" and target.kind == "central_office" and boxes:
            raise ShipmentWorkflowError("По заявкам ЦО архив отправляет только отдельные карты, без коробок")

        # Lock and validate every active member of every shipped box. Cards inside
        # boxes are represented in the manifest, but are not separate cargo units.
        boxed_cards: list[tuple[Card, uuid.UUID]] = []
        for box in boxes:
            if box.status != "active" or box.current_location_id != source.id or box.current_shipment_id is not None:
                raise ShipmentWorkflowError("Коробка изменила местонахождение или недоступна")
            if await self._active_box_placement(box.id):
                raise ShipmentWorkflowError("Нельзя отправить коробку, пока она размещена на архивной полке")
            cycle = await self.session.scalar(
                select(BoxCycle).where(BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None)).with_for_update()
            )
            if cycle is None:
                raise ShipmentWorkflowError(f"У коробки {box.box_number} нет открытого цикла")
            memberships = list((await self.session.scalars(
                select(BoxCardMembership)
                .where(BoxCardMembership.box_cycle_id == cycle.id, BoxCardMembership.removed_at.is_(None))
                .order_by(BoxCardMembership.card_id)
                .with_for_update()
            )).all())
            if not memberships:
                raise ShipmentWorkflowError(f"Нельзя отправить пустую коробку {box.box_number}")
            for membership in memberships:
                card = await self.session.scalar(
                    select(Card).where(Card.id == membership.card_id).with_for_update()
                )
                if card is None or card.status != "active" or card.custody_status != "available" or card.current_location_id != source.id or card.current_shipment_id is not None:
                    raise ShipmentWorkflowError("Карта в коробке изменила местонахождение или недоступна")
                if await has_writeoff_request(self.session, card.id):
                    raise ShipmentWorkflowError("На карту есть незавершённый запрос на списание")
                if await has_grouped_reservation(self.session, card.id):
                    raise ShipmentWorkflowError("На карту есть незавершённая заявка")
                if await self._active_card_placement(card.id):
                    raise ShipmentWorkflowError("Нельзя отправить карту, пока она размещена на архивной полке")
                boxed_cards.append((card, box.id))

        for row in standalone_rows:
            card = await self.session.scalar(
                select(Card).where(Card.id == row.card_id).with_for_update()
            )
            if card is None or card.status != "active" or card.custody_status != "available" or card.current_location_id != source.id or card.current_shipment_id is not None:
                raise ShipmentWorkflowError("Отдельная карта изменила местонахождение или недоступна")
            if await has_writeoff_request(self.session, card.id):
                raise ShipmentWorkflowError("На карту есть незавершённый запрос на списание")
            if await self._active_membership(card.id) is not None:
                raise ShipmentWorkflowError("Нельзя отправить отдельно карту, находящуюся в коробке")
            if await self._active_card_placement(card.id):
                raise ShipmentWorkflowError("Нельзя отправить карту, пока она размещена на архивной полке")

        # Archive issues to the central office are allowed only for cards covered
        # by active central-office requests. The request remains open until receipt.
        fulfilled_requests: list[ArchiveRequest] = []
        if source.kind == "archive" and target.kind == "central_office":
            card_ids = [card.id for card, _ in boxed_cards] + [row.card_id for row in standalone_rows]
            now = datetime.now(timezone.utc)
            for card_id in card_ids:
                request = await self.session.scalar(
                    select(ArchiveRequest)
                    .join(User, User.id == ArchiveRequest.requested_by)
                    .where(
                        ArchiveRequest.card_id == card_id,
                        ArchiveRequest.status == "new",
                        ArchiveRequest.fulfillment_shipment_id.is_(None),
                        User.role == "central_office",
                    )
                    .with_for_update()
                )
                if request is None:
                    raise ShipmentWorkflowError("Для каждой выдаваемой карты нужна свободная активная заявка ЦО")
                request.status = "in_progress"
                request.fulfillment_shipment_id = shipment.id
                request.fulfilled_by = actor.id
                request.updated_at = now
                fulfilled_requests.append(request)

        # Ensure each transported card has exactly one manifest row and that its
        # containing box is explicit. A duplicate is rejected by the PK as well.
        target_manifest = await self._target_box_manifest()
        if not target_manifest:
            for card, box_id in boxed_cards:
                self.session.add(ShipmentCard(shipment_id=shipment.id, card_id=card.id, box_id=box_id))

        # Persist the complete manifest while the shipment is still a draft.
        # The deferred composite FKs permit the card/box transit pointers to be
        # updated in the following flush, within this same outer transaction.
        await self.session.flush()

        now = datetime.now(timezone.utc)
        for box in boxes:
            box.current_location_id = None
            box.current_shipment_id = shipment.id
            box.updated_at = now
        for card, _box_id in boxed_cards:
            card.current_location_id = None
            card.current_shipment_id = shipment.id
            card.updated_at = now
        for row in standalone_rows:
            card = await self.session.get(Card, row.card_id)
            card.current_location_id = None
            card.current_shipment_id = shipment.id
            card.updated_at = now

        shipment.status = "in_transit"
        shipment.handed_over_at = now
        await self.session.flush()
        for archive_request in fulfilled_requests:
            await self._event(
                "archive_request.fulfillment_started", "archive_request",
                archive_request.id, actor.id, {
                    "card_id": str(archive_request.card_id),
                    "shipment_id": str(shipment.id),
                },
            )
        courier = await self.session.get(Courier, shipment.courier_id)
        await self._event("shipment.handed_over", "shipment", shipment.id, actor.id, {
            "courier_full_name": courier.full_name,
            "courier_id": str(shipment.courier_id),
            "boxes": [str(box.id) for box in boxes],
            "boxed_cards": [str(card.id) for card, _ in boxed_cards],
            "standalone_cards": [str(row.card_id) for row in standalone_rows],
        })
        for box in boxes:
            await self._event("box.shipment_handed_over", "box", box.id, actor.id, {
                "shipment_id": str(shipment.id),
                "from_location_id": str(source.id),
                "to_location_id": str(target.id),
            })
        for card, box_id in boxed_cards:
            await self._event("card.shipment_handed_over", "card", card.id, actor.id, {
                "shipment_id": str(shipment.id), "box_id": str(box_id),
                "from_location_id": str(source.id), "to_location_id": str(target.id),
            })
        for row in standalone_rows:
            await self._event("card.shipment_handed_over", "card", row.card_id, actor.id, {
                "shipment_id": str(shipment.id),
                "from_location_id": str(source.id), "to_location_id": str(target.id),
            })
        return shipment

    async def register_exception(
        self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID, note: str
    ) -> Shipment:
        """Mark an in-transit shipment as exceptional without moving its cargo."""
        actor = await self._active_user(actor_id)
        normalized_note = (note or "").strip()
        if not normalized_note:
            raise ShipmentWorkflowError("Укажите причину инцидента")
        if len(normalized_note) > 2000:
            raise ShipmentWorkflowError("Причина инцидента не должна превышать 2000 символов")

        shipment = await self.session.scalar(
            select(Shipment).where(Shipment.id == shipment_id).with_for_update()
        )
        if shipment is None or shipment.status != "in_transit":
            raise ShipmentWorkflowError("Инцидент можно зарегистрировать только для отправления в пути")

        source, target = await self._locations(
            shipment.from_location_id, shipment.to_location_id
        )

        def may_report(location: Location) -> bool:
            expected_role = {
                "branch": "branch",
                "central_office": "central_office",
                "archive": "archive",
            }[location.kind]
            return (
                actor.role == expected_role
                and (location.kind != "branch" or actor.branch_id == location.branch_id)
            )

        if not (may_report(source) or may_report(target)):
            raise ShipmentWorkflowError(
                "Зарегистрировать инцидент может сотрудник места отправления или получения"
            )

        now = datetime.now(timezone.utc)
        shipment.status = "exception"
        shipment.exception_by = actor.id
        shipment.exception_at = now
        shipment.exception_note = normalized_note
        await self.session.flush()
        await self._event("shipment.exception_registered", "shipment", shipment.id, actor.id, {
            "from_location_id": str(source.id),
            "to_location_id": str(target.id),
            "note": normalized_note,
        })
        return shipment

    async def _protected_discrepancy(self, *, actor_id, shipment_id, action, box_id=None,
                                     discrepancy_id=None, reason=None, event_id=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)') IS NOT NULL"
        )):
            return False
        params = {"actor":actor_id,"action":action,"ship":shipment_id,"box":box_id,
                  "discrepancy":discrepancy_id,"reason":reason,"event":event_id}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_discrepancy_command(uuid,text,uuid,uuid,uuid,text,bigint,uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_shipment_discrepancy_command(:actor,:action,:ship,:box,:discrepancy,:reason,:event,:key,:key)"),{**params,"key":key})
            code = "ok" if result["result_code"] == "success" else result["result_code"]
        else:
            code = await self.session.scalar(text("SELECT public.medarchive_shipment_discrepancy(:actor,:action,:ship,:box,:discrepancy,:reason,:event)"),params)
        if code != "ok":
            raise ShipmentWorkflowError({
                "scope": "Недостаточно прав для операции в этом месте",
                "missing": "Коробка не ожидается или ещё не принята",
                "extra": "Укажите существующую коробку вне состава отправления",
                "reason": "Неизвестный тип или причина",
                "original": "Выберите последнее подтверждение приёмки",
                "receipt": "Первоначальная приёмка отсутствует",
                "box": "Коробка не находится в архиве",
                "discrepancy": "Расхождение не найдено",
            }.get(code, "Отправление недоступно для операции"))
        return True

    async def record_box_discrepancy(self, *, shipment_id: uuid.UUID,
                                     box_id: uuid.UUID | None, kind: str, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="record", box_id=box_id, reason=kind, command_id=command_id):
            return
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(select(Shipment).where(
            Shipment.id == shipment_id
        ).with_for_update())
        if shipment is None or shipment.status != "in_transit":
            raise ShipmentWorkflowError("Отправление недоступно для фиксации расхождения")
        source, target = await self._locations(shipment.from_location_id, shipment.to_location_id)
        await self._authorize_location(actor, target)
        if target.kind != "archive" or source.kind not in ("branch", "central_office"):
            raise ShipmentWorkflowError("Недопустимый маршрут")
        manifest = await self.session.get(ShipmentBox, (shipment.id, box_id)) if box_id is not None else None
        if kind == "missing_box":
            if manifest is None or manifest.received_at is not None:
                raise ShipmentWorkflowError("Коробка не ожидается в этом отправлении")
            expected, observed = box_id, None
        elif kind == "extra_box":
            if manifest is not None or (box_id is not None and await self.session.get(Box, box_id) is None):
                raise ShipmentWorkflowError("Укажите существующую коробку вне состава отправления")
            expected, observed = None, box_id
        else:
            raise ShipmentWorkflowError("Неизвестный тип расхождения")
        await self.session.execute(text("""
            INSERT INTO shipment_discrepancies
                (shipment_id, kind, expected_box_id, observed_box_id, recorded_by)
            VALUES (:shipment_id, :kind, :expected, :observed, :actor)
        """), {"shipment_id": shipment.id, "kind": kind, "expected": expected,
               "observed": observed, "actor": actor.id})

    async def resolve_box_discrepancy(self, *, shipment_id: uuid.UUID,
                                      discrepancy_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="resolve", discrepancy_id=discrepancy_id, command_id=command_id):
            return await self.session.get(Shipment, shipment_id, populate_existing=True)
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(select(Shipment).where(
            Shipment.id == shipment_id
        ).with_for_update())
        if shipment is None or shipment.status not in ("in_transit", "received"):
            raise ShipmentWorkflowError("Отправление недоступно")
        source, target = await self._locations(shipment.from_location_id, shipment.to_location_id)
        await self._authorize_location(actor, target)
        if target.kind != "archive" or source.kind not in ("branch", "central_office"):
            raise ShipmentWorkflowError("Недопустимый маршрут")
        row = (await self.session.execute(text("""
            SELECT kind, expected_box_id FROM shipment_discrepancies
            WHERE id = :id AND shipment_id = :sid FOR UPDATE
        """), {"id": discrepancy_id, "sid": shipment.id})).mappings().one_or_none()
        if row is None:
            raise ShipmentWorkflowError("Расхождение не найдено")
        already = await self.session.scalar(select(DomainEvent.id).where(
            DomainEvent.aggregate_id == shipment.id,
            DomainEvent.event_type == "shipment.discrepancy_resolved",
            DomainEvent.payload["discrepancy_id"].astext == str(discrepancy_id),
        ).limit(1))
        if already is None:
            await self._event("shipment.discrepancy_resolved", "shipment", shipment.id, actor.id, {
                "discrepancy_id": str(discrepancy_id),
            })
        await self._complete_box_shipment(shipment, actor, target)
        return shipment

    async def correct_box_receipt(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID,
                                  original_event_id: int, reason_code: str, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="correct", box_id=box_id, reason=reason_code, event_id=original_event_id, command_id=command_id):
            return
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(select(Shipment).where(
            Shipment.id == shipment_id
        ).with_for_update())
        if shipment is None or shipment.status not in ("in_transit", "received"):
            raise ShipmentWorkflowError("Отправление недоступно для исправления")
        source, target = await self._locations(shipment.from_location_id, shipment.to_location_id)
        await self._authorize_location(actor, target)
        if actor.role != "archive" or target.kind != "archive" or source.kind not in ("branch", "central_office"):
            raise ShipmentWorkflowError("Исправление доступно только архиву")
        box = await self.session.scalar(select(Box).where(Box.id == box_id).with_for_update())
        if box is None:
            raise ShipmentWorkflowError("Коробка не найдена")
        prior = await self.session.scalar(select(DomainEvent.id).where(
            DomainEvent.correction_of_event_id == original_event_id,
            DomainEvent.event_type == "shipment.box_receipt_corrected",
        ).limit(1))
        if prior is not None:
            raise ShipmentWorkflowError("Приёмка уже исправлена")
        fact = ReceiptCorrectionPayload(shipment.id, box.id, original_event_id, reason_code)
        original = await self.session.get(DomainEvent, original_event_id)
        latest = await self.session.scalar(select(DomainEvent.id).where(
            DomainEvent.aggregate_type == "shipment",
            DomainEvent.aggregate_id == shipment.id,
            DomainEvent.event_type.in_(("shipment.box_received", "shipment.box_receipt_corrected")),
            DomainEvent.payload["box_id"].astext == str(box.id),
        ).order_by(DomainEvent.id.desc()).limit(1))
        if original is None or latest != original_event_id:
            raise ShipmentWorkflowError("Выберите последнее подтверждение приёмки")
        manifest = await self.session.get(ShipmentBox, (shipment.id, box.id))
        if manifest is None or manifest.received_at is None:
            raise ShipmentWorkflowError("Первоначальная приёмка отсутствует")
        from medarchive.adapters.postgresql.receipt_correction import build_receipt_correction_event
        event = build_receipt_correction_event(
            fact, original, actor_id=actor.id,
            receipt_event_type="shipment.box_received",
            correction_event_type="shipment.box_receipt_corrected",
            receipt_payload_version=1,
            allowed_reason_codes=frozenset(RECEIPT_CORRECTION_REASONS),
        )
        self.session.add(event)
        await self.session.flush()
        # Correction is a separate historical fact; no implicit reversal of
        # receipt, custody, location or shelf placement.

    async def reconfirm_box_receipt(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID,
                                    actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="reconfirm", box_id=box_id, command_id=command_id):
            return
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(select(Shipment).where(
            Shipment.id == shipment_id
        ).with_for_update())
        if shipment is None or shipment.status not in ("in_transit", "received"):
            raise ShipmentWorkflowError("Отправление недоступно")
        source, target = await self._locations(shipment.from_location_id, shipment.to_location_id)
        await self._authorize_location(actor, target)
        if actor.role != "archive" or target.kind != "archive" or source.kind not in ("branch", "central_office"):
            raise ShipmentWorkflowError("Недопустимый маршрут")
        box = await self.session.scalar(select(Box).where(Box.id == box_id).with_for_update())
        manifest = await self.session.get(ShipmentBox, (shipment.id, box_id))
        if box is None or manifest is None or manifest.received_at is None:
            raise ShipmentWorkflowError("Первоначальная приёмка отсутствует")
        if box.current_location_id != target.id or box.current_shipment_id is not None:
            raise ShipmentWorkflowError("Коробка не находится в архиве")
        latest = await self.session.scalar(select(DomainEvent).where(
            DomainEvent.aggregate_type == "shipment",
            DomainEvent.aggregate_id == shipment.id,
            DomainEvent.event_type.in_(("shipment.box_received", "shipment.box_receipt_corrected")),
            DomainEvent.payload["box_id"].astext == str(box.id),
        ).order_by(DomainEvent.id.desc()).limit(1))
        if latest is None or latest.event_type != "shipment.box_receipt_corrected":
            raise ShipmentWorkflowError("Нет исправления, требующего повторного подтверждения")
        await self._event("shipment.box_received", "shipment", shipment.id, actor.id, {
            "version": 1, "shipment_id": str(shipment.id), "box_id": str(box.id),
        })

    async def receive_box(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID,
                          actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        protected = await self._protected_transport(shipment_id=shipment_id, actor_id=actor_id, action="receive_box", box_id=box_id, command_id=command_id)
        if protected is not None:
            return protected
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(select(Shipment).where(
            Shipment.id == shipment_id
        ).with_for_update())
        if shipment is None or shipment.status not in ("in_transit", "received"):
            raise ShipmentWorkflowError("Отправление недоступно для приёмки")
        source, target = await self._locations(shipment.from_location_id, shipment.to_location_id)
        await self._authorize_location(actor, target)
        if target.kind != "archive" or source.kind not in ("branch", "central_office"):
            raise ShipmentWorkflowError("Маршрут не поддерживает приёмку коробок")
        manifest = await self.session.scalar(select(ShipmentBox).where(
            ShipmentBox.shipment_id == shipment.id, ShipmentBox.box_id == box_id
        ).with_for_update())
        if manifest is None:
            raise ShipmentWorkflowError("Коробка не входит в отправление")
        if manifest.received_at is not None:
            return shipment
        if shipment.status != "in_transit":
            raise ShipmentWorkflowError("Отправление уже закрыто")
        if await self.session.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM shipment_discrepancies d
            WHERE d.shipment_id=:sid AND d.expected_box_id=:bid AND d.kind='missing_box'
              AND NOT EXISTS (SELECT 1 FROM domain_events e WHERE e.aggregate_id=d.shipment_id
                AND e.event_type='shipment.discrepancy_resolved'
                AND e.payload->>'discrepancy_id'=d.id::text))
        """), {"sid": shipment.id, "bid": box_id}):
            raise ShipmentWorkflowError("Сначала снимите отметку «Не поступила».")
        box = await self.session.scalar(select(Box).where(Box.id == box_id).with_for_update())
        if box is None or box.current_shipment_id != shipment.id or box.current_location_id is not None:
            raise ShipmentWorkflowError("Коробка не находится в пути в этом отправлении")
        if await self._target_box_manifest():
            cards = list((await self.session.scalars(select(Card).join(
                BoxCardMembership, BoxCardMembership.card_id == Card.id
            ).join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id).where(
                BoxCycle.box_id == box_id, BoxCycle.ended_at.is_(None),
                BoxCardMembership.removed_at.is_(None),
            ).order_by(Card.id).with_for_update())).all())
        else:
            cards = list((await self.session.scalars(select(Card).join(
                ShipmentCard, ShipmentCard.card_id == Card.id
            ).where(ShipmentCard.shipment_id == shipment.id,
                    ShipmentCard.box_id == box_id).order_by(Card.id).with_for_update())).all())
        if not cards:
            raise ShipmentWorkflowError("В манифесте нет карт коробки")
        if any(card.current_shipment_id != shipment.id or card.current_location_id is not None for card in cards):
            raise ShipmentWorkflowError("Состояние карт не соответствует отправлению")
        now = datetime.now(timezone.utc)
        box.current_shipment_id = None
        box.current_location_id = target.id
        box.updated_at = now
        for card in cards:
            card.current_shipment_id = None
            card.current_location_id = target.id
            card.updated_at = now
        manifest.received_at = now
        manifest.received_by = actor.id
        await self.session.flush()
        await self._event("shipment.box_received", "shipment", shipment.id, actor.id, {
            "version": 1, "shipment_id": str(shipment.id), "box_id": str(box.id),
        })
        await self._event("box.shipment_received", "box", box.id, actor.id, {
            "shipment_id": str(shipment.id), "to_location_id": str(target.id),
        })
        for card in cards:
            await self._event("card.shipment_received", "card", card.id, actor.id, {
                "shipment_id": str(shipment.id), "to_location_id": str(target.id),
            })
        await self._complete_box_shipment(shipment, actor, target)
        return shipment

    async def _complete_box_shipment(self, shipment: Shipment, actor: User, target: Location) -> None:
        if shipment.status != "in_transit":
            return
        pending = await self.session.scalar(select(ShipmentBox.box_id).where(
            ShipmentBox.shipment_id == shipment.id, ShipmentBox.received_at.is_(None)
        ).limit(1))
        standalone = await self.session.scalar(select(ShipmentCard.card_id).where(
            ShipmentCard.shipment_id == shipment.id, ShipmentCard.box_id.is_(None)
        ).limit(1))
        unresolved = await self.session.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM shipment_discrepancies d
                WHERE d.shipment_id = :sid AND NOT EXISTS (
                    SELECT 1 FROM domain_events e
                    WHERE e.aggregate_id = d.shipment_id
                      AND e.event_type = 'shipment.discrepancy_resolved'
                      AND e.payload->>'discrepancy_id' = d.id::text
                )
            )
        """), {"sid": shipment.id})
        if pending is None and standalone is None and not unresolved:
            shipment.status = "received"
            shipment.received_by = actor.id
            shipment.received_at = datetime.now(timezone.utc)
            await self.session.flush()
            await self._event("shipment.received", "shipment", shipment.id, actor.id, {
                "to_location_id": str(target.id),
            })

    async def _target_box_manifest(self) -> bool:
        return bool(await self.session.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM pg_trigger
                WHERE tgrelid='public.shipment_boxes'::regclass
                AND tgname='trg_shipment_boxes_rehearsal_manifest' AND tgenabled='O')
        """)))

    async def receive(self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        """Receive an ordinary in-transit shipment after full manifest validation."""
        protected = await self._protected_transport(shipment_id=shipment_id, actor_id=actor_id, action="receive", command_id=command_id)
        if protected is not None:
            return protected
        if await self._target_box_manifest():
            async with self.session.begin_nested():
                shipment = await self.session.scalar(select(Shipment).where(
                    Shipment.id == shipment_id).with_for_update())
                if shipment is None or shipment.status != "in_transit":
                    raise ShipmentWorkflowError("Отправление недоступно для приёмки")
                boxes = list((await self.session.scalars(select(ShipmentBox.box_id).where(
                    ShipmentBox.shipment_id == shipment_id).order_by(ShipmentBox.box_id))).all())
                if not boxes:
                    raise ShipmentWorkflowError("Подтвердите получение карт по групповой заявке")
                for box_id in boxes:
                    await self.receive_box(shipment_id=shipment_id, box_id=box_id, actor_id=actor_id)
                return shipment
        return await self._receive(
            shipment_id=shipment_id, actor_id=actor_id, expected_status="in_transit",
        )

    async def resolve_exception(
        self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID, resolution_note: str
    ) -> Shipment:
        """Resolve an incident only by receiving the complete, verified shipment."""
        normalized_note = (resolution_note or "").strip()
        if not normalized_note:
            raise ShipmentWorkflowError("Укажите результат проверки отправления")
        if len(normalized_note) > 2000:
            raise ShipmentWorkflowError("Результат проверки не должен превышать 2000 символов")
        return await self._receive(
            shipment_id=shipment_id, actor_id=actor_id, expected_status="exception",
            exception_resolution_note=normalized_note,
        )

    async def _receive(
        self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID,
        expected_status: str, exception_resolution_note: str | None = None,
    ) -> Shipment:
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(
            select(Shipment).where(Shipment.id == shipment_id).with_for_update()
        )
        if shipment is None or shipment.status != expected_status:
            if expected_status == "exception":
                raise ShipmentWorkflowError("Инцидент не найден или уже разрешён")
            raise ShipmentWorkflowError("Отправление не найдено или уже не находится в пути")
        source, target = await self._locations(
            shipment.from_location_id, shipment.to_location_id
        )
        await self._authorize_location(actor, target)
        if target.kind == "archive" and source.kind in ("branch", "central_office"):
            has_discrepancies = await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM shipment_discrepancies WHERE shipment_id = :sid)
            """), {"sid": shipment.id})
            if has_discrepancies:
                raise ShipmentWorkflowError("Примите коробки по отдельности и обработайте расхождения")

        boxes = list((await self.session.scalars(
            select(Box)
            .join(ShipmentBox, ShipmentBox.box_id == Box.id)
            .where(ShipmentBox.shipment_id == shipment.id)
            .order_by(Box.id)
            .with_for_update()
        )).all())
        rows = list((await self.session.scalars(
            select(ShipmentCard)
            .where(ShipmentCard.shipment_id == shipment.id)
            .order_by(ShipmentCard.card_id)
        )).all())
        if not boxes and not rows:
            raise ShipmentWorkflowError("Нельзя принять пустое отправление")

        box_ids = {box.id for box in boxes}
        expected_boxed: dict[uuid.UUID, uuid.UUID] = {}
        for box in boxes:
            if box.current_shipment_id != shipment.id or box.current_location_id is not None:
                raise ShipmentWorkflowError("Состояние коробки не соответствует отправлению")
            cycle = await self.session.scalar(
                select(BoxCycle).where(BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None)).with_for_update()
            )
            if cycle is None:
                raise ShipmentWorkflowError("У отправляемой коробки отсутствует открытый цикл")
            members = list((await self.session.scalars(
                select(BoxCardMembership).where(
                    BoxCardMembership.box_cycle_id == cycle.id,
                    BoxCardMembership.removed_at.is_(None),
                )
            )).all())
            for membership in members:
                expected_boxed[membership.card_id] = box.id

        manifest = {row.card_id: row.box_id for row in rows}
        if manifest != expected_boxed | {card_id: box_id for card_id, box_id in manifest.items() if box_id is None}:
            raise ShipmentWorkflowError("Состав отправления не совпадает с фактическим составом коробок")
        if any(box_id is not None and box_id not in box_ids for box_id in manifest.values()):
            raise ShipmentWorkflowError("Манифест содержит неизвестную коробку")

        cards: list[Card] = []
        for row in rows:
            card = await self.session.scalar(
                select(Card).where(Card.id == row.card_id).with_for_update()
            )
            if card is None or card.current_shipment_id != shipment.id or card.current_location_id is not None:
                raise ShipmentWorkflowError("Состояние карты не соответствует отправлению")
            if row.box_id != expected_boxed.get(card.id) and row.box_id is not None:
                raise ShipmentWorkflowError("Карта указана не в той коробке")
            if row.box_id is None:
                if card.id in expected_boxed:
                    raise ShipmentWorkflowError("Карта из коробки ошибочно указана отдельно")
                if await self._active_membership(card.id) is not None:
                    raise ShipmentWorkflowError("Отдельная карта числится в активной коробке")
            cards.append(card)

        # Every active card inside every shipped box must be represented in the
        # manifest. Every standalone manifest row must not be in an active box.
        if set(expected_boxed) - set(manifest):
            raise ShipmentWorkflowError("В манифесте отсутствуют карты из коробки")

        now = datetime.now(timezone.utc)
        for box in boxes:
            box.current_shipment_id = None
            box.current_location_id = target.id
            box.updated_at = now
        for card in cards:
            card.current_shipment_id = None
            card.current_location_id = target.id
            card.updated_at = now

        shipment.status = "received"
        shipment.received_by = actor.id
        shipment.received_at = now

        completed_archive_requests: list[ArchiveRequest] = []
        if target.kind == "central_office" and source.kind == "archive":
            for card in cards:
                request = await self.session.scalar(
                    select(ArchiveRequest).where(
                        ArchiveRequest.card_id == card.id,
                        ArchiveRequest.status == "in_progress",
                        ArchiveRequest.fulfillment_shipment_id == shipment.id,
                    ).with_for_update()
                )
                if request is None:
                    raise ShipmentWorkflowError("Для принятой архивной карты не найдена связанная заявка ЦО")
                request.status = "completed"
                request.completed_at = now
                request.updated_at = now
                completed_archive_requests.append(request)

        await self.session.flush()
        for archive_request in completed_archive_requests:
            await self._event(
                "archive_request.completed", "archive_request",
                archive_request.id, actor.id, {
                    "card_id": str(archive_request.card_id),
                    "shipment_id": str(shipment.id),
                },
            )
        if exception_resolution_note is None:
            event_type = "shipment.received"
            event_payload = {
                "to_location_id": str(target.id),
                "boxes": [str(box.id) for box in boxes],
                "cards": [str(card.id) for card in cards],
            }
        else:
            event_type = "shipment.exception_resolved"
            event_payload = {
                "resolution": "complete_manifest_verified",
                "resolution_note": exception_resolution_note,
                "original_exception_by": str(shipment.exception_by),
                "original_exception_at": shipment.exception_at.isoformat(),
                "original_exception_note": shipment.exception_note,
                "to_location_id": str(target.id),
                "boxes": [str(box.id) for box in boxes],
                "cards": [str(card.id) for card in cards],
            }
        await self._event(event_type, "shipment", shipment.id, actor.id, event_payload)
        for box in boxes:
            await self._event("box.shipment_received", "box", box.id, actor.id, {
                "shipment_id": str(shipment.id), "to_location_id": str(target.id),
            })
        for card in cards:
            await self._event("card.shipment_received", "card", card.id, actor.id, {
                "shipment_id": str(shipment.id), "to_location_id": str(target.id),
            })
        return shipment

    async def _draft_and_actor(self, shipment_id: uuid.UUID, actor_id: uuid.UUID) -> tuple[Shipment, User]:
        actor = await self._active_user(actor_id)
        shipment = await self.session.scalar(
            select(Shipment).where(Shipment.id == shipment_id).with_for_update()
        )
        if shipment is None or shipment.status != "draft":
            raise ShipmentWorkflowError("Черновик отправления не найден или уже передан курьеру")
        if shipment.issued_by != actor.id:
            raise ShipmentWorkflowError("Операция доступна только автору черновика")
        return shipment, actor

    async def _active_user(self, user_id: uuid.UUID) -> User:
        user = await self.session.get(User, user_id)
        if user is None or not user.is_active:
            raise ShipmentWorkflowError("Пользователь не найден или неактивен")
        return user

    async def _locations(
        self, *location_ids: uuid.UUID
    ) -> tuple[Location, ...]:
        """Lock multiple locations in a stable order to avoid cross-route deadlocks."""
        unique_ids = sorted(set(location_ids), key=str)
        locked: dict[uuid.UUID, Location] = {}
        for location_id in unique_ids:
            locked[location_id] = await self._location(location_id)
        return tuple(locked[location_id] for location_id in location_ids)

    async def _location(self, location_id: uuid.UUID) -> Location:
        # A location row is the serialization point shared with admin branch
        # deactivation. Lock it before any inventory or shipment mutation.
        location = await self.session.scalar(
            select(Location).where(Location.id == location_id).with_for_update()
        )
        if location is None or not location.is_active:
            raise ShipmentWorkflowError("Место хранения не найдено или неактивно")
        return location

    async def _authorize_location(self, user: User, location: Location) -> None:
        expected_role = {
            "branch": "branch",
            "central_office": "central_office",
            "archive": "archive",
        }[location.kind]
        if user.role != expected_role:
            raise ShipmentWorkflowError("Недостаточно прав для операции в этом месте")
        if location.kind == "branch" and user.branch_id != location.branch_id:
            raise ShipmentWorkflowError("Нет доступа к указанному филиалу")

    async def _has_active_manifest_box(self, box_id: uuid.UUID) -> bool:
        return await self.session.scalar(
            select(ShipmentBox.box_id)
            .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
            .where(
                ShipmentBox.box_id == box_id,
                Shipment.status.in_(("draft", "in_transit", "exception")),
            )
            .limit(1)
        ) is not None

    async def _has_active_manifest_card(self, card_id: uuid.UUID) -> bool:
        result = await self.session.scalar(
            select(ShipmentCard.card_id)
            .join(Shipment, Shipment.id == ShipmentCard.shipment_id)
            .where(
                ShipmentCard.card_id == card_id,
                Shipment.status.in_(("draft", "in_transit")),
            )
            .limit(1)
        )
        return result is not None

    async def _active_card_placement(self, card_id: uuid.UUID) -> bool:
        result = await self.session.scalar(
            select(CardPlacement.id).where(
                CardPlacement.card_id == card_id,
                CardPlacement.removed_at.is_(None),
            ).limit(1)
        )
        return result is not None

    async def _active_box_placement(self, box_id: uuid.UUID) -> bool:
        result = await self.session.scalar(
            select(BoxPlacement.id).where(
                BoxPlacement.box_id == box_id,
                BoxPlacement.removed_at.is_(None),
            ).limit(1)
        )
        return result is not None

    async def _active_membership(self, card_id: uuid.UUID) -> BoxCardMembership | None:
        return await self.session.scalar(
            select(BoxCardMembership)
            .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
            .where(
                BoxCardMembership.card_id == card_id,
                BoxCardMembership.removed_at.is_(None),
                BoxCycle.ended_at.is_(None),
            )
            .with_for_update()
        )

    async def _event(
        self, event_type: str, aggregate_type: str, aggregate_id: uuid.UUID,
        actor_id: uuid.UUID, payload: dict,
    ) -> None:
        self.session.add(DomainEvent(
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            actor_user_id=actor_id,
            payload=payload,
        ))
        await self.session.flush()
