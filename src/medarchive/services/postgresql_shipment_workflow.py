"""Transactional shipment workflow for the PostgreSQL target model.

The caller owns the transaction (Database.transaction()). Repositories and this
workflow never commit independently.
"""
from __future__ import annotations

import json
import uuid
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Box, Card, Shipment, ShipmentBox

RECEIPT_CORRECTION_REASONS = {
    "wrong_box": "Ошибочно выбрана коробка",
    "erroneous_confirmation": "Ошибочное подтверждение приёмки",
}


class ShipmentWorkflowError(ValueError):
    """A requested logistics transition violates a business rule."""


class PostgreSQLShipmentWorkflow:
    """Dispatch complete manifests and receive one whole box per command."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _protected_pack(self, *, actor_id, action, location_id=None, box_id=None,
                              card_ids=None, preserve=False, command_id=None, service_year=None):
        key = command_id or uuid.uuid4()
        result = await self.session.scalar(text("""
            SELECT public.medarchive_pack_command(:actor,:location,:box,CAST(:cards AS uuid[]),
                :action,:preserve,:key,:key,:year)
        """), {"actor": actor_id, "location": location_id, "box": box_id, "cards": list(card_ids or []),
               "action": action, "preserve": preserve, "key": key, "year": service_year})
        code = result["result_code"]
        if code == "success":
            return uuid.UUID(result["result_payload"]["box_id"])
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
            "year": "Год карты должен совпадать с годом первоначальной коробки",
            "not_member": "Карта не числится в этой коробке",
        }
        raise ShipmentWorkflowError(errors.get(code, "Операция отклонена"))

    async def create_box(
        self,
        *,
        location_id: uuid.UUID,
        actor_id: uuid.UUID,
        card_ids: list[uuid.UUID] | None = None, command_id: uuid.UUID | None = None,
        service_year: int | None = None,
    ) -> Box:
        """A missing year explicitly denotes mixed packing of existing cards."""
        bid = await self._protected_pack(actor_id=actor_id, action="create", location_id=location_id,
                                         card_ids=card_ids, command_id=command_id, service_year=service_year)
        return await self.session.get(Box, bid, populate_existing=True)

    async def change_box_year(self, *, actor_id, box_id, service_year, reason=None, command_id=None):
        result = await self.session.scalar(text("""
            SELECT public.medarchive_box_year_command(:actor,:box,:year,:reason,:key,:key)
        """), {"actor": actor_id, "box": box_id, "year": service_year, "reason": reason,
               "key": command_id or uuid.uuid4()})
        code = result["result_code"]
        if code != "success":
            raise ShipmentWorkflowError({
                "reason": "Укажите причину исправления года",
                "no_grant": "Нет полномочия на исправление данных карты",
                "unchanged": "Год не изменился",
                "conflict": "Карта с такими данными уже зарегистрирована. Год не изменён.",
            }.get(code, "Изменение года недоступно"))
        return result["result_payload"]

    async def write_off_box(self, *, box_id: uuid.UUID, actor_id: uuid.UUID,
                            command_id: uuid.UUID | None = None,
                            correlation_id: uuid.UUID | None = None) -> Box:
        """Write off an empty, stationary box while preserving its lifecycle history."""
        command_id = command_id or uuid.uuid4()
        result = await self.session.scalar(text(
            "SELECT public.medarchive_box_writeoff(:actor,:box,:command,:correlation)"
        ), {"actor": actor_id, "box": box_id, "command": command_id,
            "correlation": correlation_id or command_id})
        if result["result_code"] != "success":
            raise ShipmentWorkflowError("Коробка недоступна для списания")
        return await self.session.get(Box, box_id, populate_existing=True)

    async def add_card_to_box(self, *, box_id, card_id, actor_id, command_id=None):
        await self._protected_pack(actor_id=actor_id, action="add", box_id=box_id,
                                   card_ids=[card_id], command_id=command_id)

    async def remove_card_from_box(self, *, box_id, card_id, actor_id,
                                   preserve_archive_placement=False, command_id=None):
        await self._protected_pack(actor_id=actor_id, action="remove", box_id=box_id, card_ids=[card_id],
                                   preserve=preserve_archive_placement, command_id=command_id)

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
        raise ShipmentWorkflowError("Защищённая команда перегруппировки недоступна")

    async def _protected_draft(self, *, actor_id, action, shipment_id=None, source=None, target=None, courier=None, boxes=None, command_id=None, correlation_id=None):
        params = {"actor":actor_id,"action":action,"shipment":shipment_id,"source":source,
                  "target":target,"courier":courier,"boxes":list(boxes or [])}
        key = command_id or uuid.uuid4()
        result = await self.session.scalar(text("SELECT public.medarchive_shipment_draft_command(:actor,:action,:shipment,:source,:target,:courier,CAST(:boxes AS uuid[]),:key,:correlation)"),
                                           {**params, "key": key, "correlation": correlation_id or key})
        code = result["result_code"]
        if code == "success":
            if correlation_id is not None and result["correlation_id"] != str(correlation_id):
                raise ShipmentWorkflowError("Распределение уже было сохранено с другим составом. Обновите страницу.")
            return uuid.UUID(result["result_payload"]["shipment_id"])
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
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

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
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

    async def cancel_draft(self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        protected = await self._protected_draft(actor_id=actor_id,action="cancel",shipment_id=shipment_id, command_id=command_id)
        if protected is not None:
            return await self.session.get(Shipment,protected,populate_existing=True)
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

    async def add_box(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        protected = await self._protected_draft(actor_id=actor_id,action="add",shipment_id=shipment_id,boxes=[box_id], command_id=command_id)
        if protected is not None:
            return
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

    async def _protected_transport(self, *, shipment_id, actor_id, action, box_id=None, command_id=None):
        params = {"actor":actor_id,"action":action,"ship":shipment_id,"box":box_id}
        key = command_id or uuid.uuid4()
        result = await self.session.scalar(text("SELECT public.medarchive_shipment_transport_command(:actor,:action,:ship,:box,:key,:key)"),{**params,"key":key})
        code = "ok" if result["result_code"] == "success" else result["result_code"]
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
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

    async def _protected_discrepancy(self, *, actor_id, shipment_id, action, box_id=None,
                                     discrepancy_id=None, reason=None, event_id=None, command_id=None):
        params = {"actor":actor_id,"action":action,"ship":shipment_id,"box":box_id,
                  "discrepancy":discrepancy_id,"reason":reason,"event":event_id}
        key = command_id or uuid.uuid4()
        result = await self.session.scalar(text("SELECT public.medarchive_shipment_discrepancy_command(:actor,:action,:ship,:box,:discrepancy,:reason,:event,:key,:key)"),{**params,"key":key})
        code = "ok" if result["result_code"] == "success" else result["result_code"]
        if code != "ok":
            raise ShipmentWorkflowError({
                "scope": "Недостаточно прав для операции в этом месте",
                "missing": "Коробка не ожидается или ещё не принята",
                "extra": "Укажите существующую коробку вне состава отправления",
                "reason": "Неизвестный тип или причина",
                "original": "Выберите последнее подтверждение приёмки",
                "receipt": "Первоначальная приёмка отсутствует",
                "box": "Коробка недоступна для исправления приёмки",
                "discrepancy": "Расхождение не найдено",
            }.get(code, "Отправление недоступно для операции"))
        return True

    async def record_box_discrepancy(self, *, shipment_id: uuid.UUID,
                                     box_id: uuid.UUID | None, kind: str, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="record", box_id=box_id, reason=kind, command_id=command_id):
            return
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

    async def resolve_box_discrepancy(self, *, shipment_id: uuid.UUID,
                                      discrepancy_id: uuid.UUID, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> Shipment:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="resolve", discrepancy_id=discrepancy_id, command_id=command_id):
            return await self.session.get(Shipment, shipment_id, populate_existing=True)
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")

    async def correct_box_receipt(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID,
                                  original_event_id: int, reason_code: str, actor_id: uuid.UUID, command_id: uuid.UUID | None = None) -> None:
        if await self._protected_discrepancy(actor_id=actor_id, shipment_id=shipment_id, action="correct", box_id=box_id, reason=reason_code, event_id=original_event_id, command_id=command_id):
            return
        raise ShipmentWorkflowError("Требуется защищённая команда PostgreSQL")


    async def receive_box(self, *, shipment_id: uuid.UUID, box_id: uuid.UUID, actor_id: uuid.UUID,
                          actual_count: int, composition_mismatch: bool = False,
                          command_id: uuid.UUID | None = None) -> dict:
        """A discrepancy is a durable result. The HTTP handler commits both outcomes."""
        if type(actual_count) is not int or not 0 <= actual_count <= 2147483647:
            raise ShipmentWorkflowError("Укажите фактическое количество карт")
        result = await self.session.scalar(text("""
            SELECT public.medarchive_receive_box_command(:actor,:ship,:box,:actual,:mismatch,:key,:key)
        """), dict(actor=actor_id, ship=shipment_id, box=box_id, actual=actual_count,
                   mismatch=composition_mismatch, key=command_id or uuid.uuid4()))
        code = result["result_code"]
        if code != "success":
            raise ShipmentWorkflowError({
                "missing": "Сначала снимите отметку о непоступлении коробки",
                "scope": "Получатель не совпадает с подразделением",
                "idempotency_key_reused": "Изменились параметры попытки. Обновите страницу.",
            }.get(code, "Коробка недоступна для приёмки"))
        return result["result_payload"]

    async def receive_issue(self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID,
                            actual_count: int, composition_mismatch: bool = False,
                            command_id: uuid.UUID | None = None) -> dict:
        if type(actual_count) is not int or not 0 <= actual_count <= 2147483647:
            raise ShipmentWorkflowError("Укажите фактическое количество карт")
        return await self._issue_receipt(actor_id, shipment_id, command_id,
                                         actual=actual_count, mismatch=composition_mismatch)

    async def correct_issue_receipt(self, *, shipment_id: uuid.UUID, actor_id: uuid.UUID,
                                    original_event_id: int, reason: str,
                                    command_id: uuid.UUID | None = None) -> None:
        if not reason.strip() or not 0 < original_event_id < 2**63:
            raise ShipmentWorkflowError("Укажите причину и действующую приёмку")
        await self._issue_receipt(actor_id, shipment_id, command_id, event=original_event_id, reason=reason.strip())

    async def _issue_receipt(self, actor_id, shipment_id, command_id, *, actual=None, mismatch=None,
                             event=None, reason=None):
        result = await self.session.scalar(text("""
            SELECT public.medarchive_issue_receipt_command(:actor,:ship,:actual,:mismatch,:event,:reason,:key,:key)
        """), dict(actor=actor_id, ship=shipment_id, actual=actual, mismatch=mismatch,
                   event=event, reason=reason, key=command_id or uuid.uuid4()))
        code = result["result_code"]
        if code != "success":
            raise ShipmentWorkflowError({
                "scope": "Отправление недоступно для этого подразделения",
                "original": "Приёмка уже изменилась. Обновите страницу.",
                "subsequent": "После приёмки с картами проводились операции. Исправление невозможно.",
                "idempotency_key_reused": "Изменились параметры попытки. Обновите страницу.",
            }.get(code, "Операция недоступна для этого отправления"))
        return result["result_payload"]
