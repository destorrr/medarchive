"""Shared branch and central office requests through protected commands.

The caller owns the transaction. Do not wire to legacy request routes.
"""
import json
from uuid import UUID, uuid4
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession


class GroupedRequestError(ValueError):
    pass


class PostgreSQLGroupedRequests:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _protected_draft(self, *, actor_id, action, request_id=None, card_ids=None, command_id=None):
        params = {"actor": actor_id, "action": action, "request": request_id,
                  "cards": list(card_ids or [])}
        key = command_id or uuid4()
        result = await self.session.scalar(text(
            "SELECT public.medarchive_grouped_draft_command(:actor,:action,:request,CAST(:cards AS uuid[]),:key,:key)"
        ), {**params, "key": key})
        code = result["result_code"]
        rid = UUID(result["result_payload"]["request_id"]) if code == "success" else None
        if code != "success":
            raise GroupedRequestError({
                "scope": "Недостаточно прав",
                "draft": "Черновик недоступен",
                "empty": "Выберите хотя бы одну карту",
                "duplicate": "Карты не должны повторяться",
                "card": "Карта недоступна в архиве",
                "writeoff": "На карту есть незавершённый запрос на списание",
                "reserved": "Карта уже зарезервирована",
            }.get(code, "Операция недоступна"))
        return rid

    async def create_draft(self, *, actor_id: UUID, card_ids: list[UUID], command_id: UUID | None = None) -> UUID:
        return await self._protected_draft(actor_id=actor_id, action="create", card_ids=card_ids, command_id=command_id)

    async def edit_draft(self, *, request_id: UUID, actor_id: UUID, card_ids: list[UUID], command_id: UUID | None = None):
        await self._protected_draft(actor_id=actor_id, action="edit", request_id=request_id,
                                    card_ids=card_ids, command_id=command_id)

    async def submit(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        await self._protected_draft(actor_id=actor_id, action="submit", request_id=request_id, command_id=command_id)

    async def _protected_process(self, *, actor_id, action, request_id, item_id=None, box_id=None, comment="", command_id=None):
        try:
            async with self.session.begin_nested():
                params = {"actor": actor_id, "action": action, "request": request_id,
                          "item": item_id, "box": box_id, "comment": comment}
                key = command_id or uuid4()
                result = await self.session.scalar(text(
                    "SELECT public.medarchive_grouped_process_command(:actor,:action,:request,:item,:box,:comment,:key,:key)"
                ), {**params, "key": key})
                code = "ok" if result["result_code"] == "success" else result["result_code"]
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "P0001":
                raise GroupedRequestError("Карта недоступна для обработки") from exc
            raise
        if code != "ok":
            raise GroupedRequestError({
                "scope": "Недостаточно прав",
                "request": "Заявка недоступна для обработки",
                "empty": "В заявке нет карт",
                "item": "Позиция недоступна для операции",
                "comment": "Укажите комментарий",
                "membership": "Карта не найдена в указанной коробке",
            }.get(code, "Операция недоступна"))

    async def start_processing(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        """Begin picking without changing storage or the physical results."""
        await self._protected_process(actor_id=actor_id, action="start", request_id=request_id, command_id=command_id)

    async def confirm_found(self, *, request_id: UUID, item_ids: list[UUID], actor_id: UUID,
                            command_id: UUID | None = None):
        try:
            async with self.session.begin_nested():
                result = await self.session.scalar(text("""
                    SELECT public.medarchive_grouped_found_command(:actor,:request,CAST(:items AS uuid[]),:key,:key)
                """), dict(actor=actor_id, request=request_id, items=item_ids, key=command_id or uuid4()))
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "P0001":
                raise GroupedRequestError("Извлечение не выполнено. Проверьте хранение выбранных карт.") from exc
            raise
        if result["result_code"] != "success":
            raise GroupedRequestError("Выберите необработанные карты одной доступной заявки.")

    async def locate(self, *, request_id: UUID, item_id: UUID, actor_id: UUID, box_id: UUID,
                     command_id: UUID | None = None):
        await self._protected_process(actor_id=actor_id, action="locate", request_id=request_id,
                                      item_id=item_id, box_id=box_id, command_id=command_id)

    async def reopen(self, *, request_id: UUID, shipment_id: UUID, actor_id: UUID,
                     command_id: UUID | None = None):
        await self._protected_fulfill(actor_id=actor_id, action="reopen", request_id=request_id,
                                      shipment_id=shipment_id, command_id=command_id)

    async def complete_empty(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        await self._protected_process(actor_id=actor_id, action="complete_empty", request_id=request_id,
                                      command_id=command_id)

    async def remove_item(self, *, request_id: UUID, item_id: UUID, actor_id: UUID,
                          target_box_id: UUID | None = None, comment: str = "", command_id: UUID | None = None):
        await self._protected_process(actor_id=actor_id, action="remove", request_id=request_id, item_id=item_id, box_id=target_box_id, comment=comment, command_id=command_id)

    async def restore_item(self, *, request_id: UUID, item_id: UUID, actor_id: UUID,
                           source_box_id: UUID | None = None, command_id: UUID | None = None):
        await self._protected_process(actor_id=actor_id, action="restore", request_id=request_id, item_id=item_id, box_id=source_box_id, command_id=command_id)

    async def _protected_fulfill(self, *, actor_id, action, request_id=None, shipment_id=None,
                                  courier_id=None, command_id=None):
        result = await self.session.scalar(text("""
            SELECT public.medarchive_grouped_fulfill_command(
                :actor,:action,:request,:ship,:courier,:key,:key)
        """), dict(actor=actor_id, action=action, request=request_id, ship=shipment_id,
                   courier=courier_id, key=command_id or uuid4()))
        code = result["result_code"]
        if code != "success":
            raise GroupedRequestError({
                "scope": "Недостаточно прав",
                "author": "Черновик доступен только его автору",
                "processing": "Завершите обработку всех позиций",
                "empty": "Нет карт для выдачи",
                "courier": "Выберите активного курьера",
                "card": "Карта недоступна для операции",
            }.get(code, "Отправление недоступно"))
        return UUID(result["result_payload"]["shipment_id"])

    async def create_fulfillment_draft(self, *, request_id: UUID, actor_id: UUID, courier_id: UUID,
                                       command_id: UUID | None = None) -> UUID:
        return await self._protected_fulfill(actor_id=actor_id, action="create", request_id=request_id,
            courier_id=courier_id, command_id=command_id)

    async def change_fulfillment_courier(self, *, shipment_id: UUID, actor_id: UUID, courier_id: UUID,
                                          request_id: UUID | None = None,
                                         command_id: UUID | None = None):
        await self._protected_fulfill(actor_id=actor_id, action="courier", shipment_id=shipment_id, request_id=request_id,
                                      courier_id=courier_id, command_id=command_id)

    async def handover(self, *, shipment_id: UUID, actor_id: UUID, request_id: UUID | None = None,
                       command_id: UUID | None = None):
        await self._protected_fulfill(actor_id=actor_id, action="handover", shipment_id=shipment_id,
                                      request_id=request_id, command_id=command_id)

    async def mark_not_found(self, *, request_id: UUID, item_id: UUID, actor_id: UUID,
                             comment: str = "", command_id: UUID | None = None):
        """Record a missing card without requiring a reason catalog or changing storage."""
        await self._protected_process(actor_id=actor_id, action="not_found", request_id=request_id,
                                      item_id=item_id, comment=comment, command_id=command_id)

    async def cancel(self, *, request_id: UUID, actor_id: UUID, reason: str = "",
                     return_boxes: dict[UUID, UUID] | None = None, command_id: UUID | None = None):
        """Cancel the whole request before handover, returning extracted cards."""
        try:
            async with self.session.begin_nested():
                params = {"actor": actor_id, "request": request_id, "reason": reason,
                          "boxes": json.dumps({str(k): str(v) for k,v in (return_boxes or {}).items()})}
                key = command_id or uuid4()
                result = await self.session.scalar(text(
                    "SELECT public.medarchive_grouped_cancel_command(:actor,:request,:reason,CAST(:boxes AS jsonb),:key,:key)"
                ), {**params, "key": key})
                code = "ok" if result["result_code"] == "success" else result["result_code"]
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "P0001":
                raise GroupedRequestError("Карта недоступна для возврата") from exc
            raise
        if code != "ok":
            raise GroupedRequestError({
                "author": "Отменить черновик может только автор",
                "reason": "Отмена доступна архиву с указанием причины",
                "handover": "После передачи отмена невозможна",
                "box": "Укажите коробку для возврата карты",
            }.get(code, "Заявка недоступна для отмены"))
