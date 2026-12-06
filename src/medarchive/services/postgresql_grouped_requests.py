"""Grouped P09 draft commands for the coordinated target-schema switch.

The caller owns the transaction. Do not wire to legacy request routes.
"""
import json
from medarchive.services.postgresql_reservations import has_writeoff_request
from uuid import UUID, uuid4
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow


class GroupedRequestError(ValueError):
    pass


class PostgreSQLGroupedRequests:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _actor(self, actor_id: UUID, role: str = "central_office"):
        actor = await self.session.scalar(text("""
            SELECT id FROM users WHERE id=:actor AND role=:role
            AND is_active FOR UPDATE
        """), {"actor": actor_id, "role": role})
        if actor is None:
            raise GroupedRequestError("Недостаточно прав")

    async def _draft(self, request_id: UUID, actor_id: UUID):
        await self._actor(actor_id)
        row = (await self.session.execute(text("""
            SELECT status, requested_by FROM archive_requests
            WHERE id=:id FOR UPDATE
        """), {"id": request_id})).one_or_none()
        if row is None or row.requested_by != actor_id or row.status != "draft":
            raise GroupedRequestError("Черновик недоступен")

    async def _event(self, request_id: UUID, actor_id: UUID, name: str, payload=None):
        await self.session.execute(text("""
            INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES (:name,'archive_request',:id,:actor,CAST(:payload AS jsonb))
        """), {"name": name, "id": request_id, "actor": actor_id, "payload": json.dumps(payload or {})})

    async def _replace_items(self, request_id: UUID, actor_id: UUID, card_ids: list[UUID]):
        if len(card_ids) != len(set(card_ids)):
            raise GroupedRequestError("Карты не должны повторяться")
        params = {"id": request_id, "actor": actor_id}
        existing = set((await self.session.scalars(text("""
            SELECT card_id FROM archive_request_items
            WHERE request_id=:id AND status='pending' FOR UPDATE
        """), params)).all())
        selected = set(card_ids)
        for card_id in sorted(existing | selected, key=str):
            card = (await self.session.execute(text("""
                SELECT c.id, c.status, c.custody_status, c.current_shipment_id,
                       l.kind, l.is_active
                FROM cards c LEFT JOIN locations l ON l.id=c.current_location_id
                WHERE c.id=:card FOR UPDATE OF c
            """), {"card": card_id})).one_or_none()
            if card_id not in selected:
                continue
            if (card is None or card.status != "active" or card.custody_status != "available"
                    or card.kind != "archive" or not card.is_active
                    or card.current_shipment_id is not None):
                raise GroupedRequestError("Карта недоступна в архиве")
            if await has_writeoff_request(self.session, card_id):
                raise GroupedRequestError("На карту есть незавершённый запрос на списание")
            if await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM archive_request_items
                WHERE card_id=:card AND reservation_active AND request_id<>:id)
                OR EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                WHERE sc.card_id=:card AND s.status IN ('draft','in_transit','partially_received'))
            """), {**params, "card": card_id}):
                raise GroupedRequestError("Карта уже зарезервирована")
        for card_id in sorted(existing - selected, key=str):
            await self.session.execute(text("""
                UPDATE archive_request_items SET status='removed_by_central_office',
                    reservation_active=false, resolved_at=now(), resolved_by=:actor, updated_at=now()
                WHERE request_id=:id AND card_id=:card AND status='pending'
            """), {**params, "card": card_id})
            await self._event(request_id, actor_id, "archive_request.item_removed_by_central_office")
        for card_id in sorted(selected - existing, key=str):
            await self.session.execute(text("""
                INSERT INTO archive_request_items(request_id,card_id,status,reservation_active,added_at,added_by)
                VALUES (:id,:card,'pending',true,now(),:actor)
            """), {**params, "card": card_id})
            await self._event(request_id, actor_id, "archive_request.item_added")

    async def _protected_draft(self, *, actor_id, action, request_id=None, card_ids=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_grouped_draft(uuid,text,uuid,uuid[])') IS NOT NULL"
        )):
            return None
        params = {"actor": actor_id, "action": action, "request": request_id,
                  "cards": list(card_ids or [])}
        if await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_grouped_draft_command(uuid,text,uuid,uuid[],uuid,uuid)') IS NOT NULL"
        )):
            key = command_id or uuid4()
            result = await self.session.scalar(text(
                "SELECT public.medarchive_grouped_draft_command(:actor,:action,:request,CAST(:cards AS uuid[]),:key,:key)"
            ), {**params, "key": key})
            code = result["result_code"]
            rid = UUID(result["result_payload"]["request_id"]) if code == "success" else None
        else:
            row = (await self.session.execute(text(
                "SELECT * FROM public.medarchive_grouped_draft(:actor,:action,:request,CAST(:cards AS uuid[]))"
            ), params)).one()
            code = "success" if row.result_code == "ok" else row.result_code
            rid = row.request_id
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
        protected = await self._protected_draft(actor_id=actor_id, action="create", card_ids=card_ids, command_id=command_id)
        if protected is not None:
            return protected
        async with self.session.begin_nested():
            await self._actor(actor_id)
            request_id = await self.session.scalar(text("""
                INSERT INTO archive_requests(requested_by,status)
                VALUES (:actor,'draft') RETURNING id
            """), {"actor": actor_id})
            await self._event(request_id, actor_id, "archive_request.created")
            await self._replace_items(request_id, actor_id, card_ids)
        return request_id

    async def edit_draft(self, *, request_id: UUID, actor_id: UUID, card_ids: list[UUID], command_id: UUID | None = None):
        if await self._protected_draft(actor_id=actor_id, action="edit", request_id=request_id, card_ids=card_ids, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            await self._draft(request_id, actor_id)
            await self._replace_items(request_id, actor_id, card_ids)

    async def submit(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        if await self._protected_draft(actor_id=actor_id, action="submit", request_id=request_id, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            await self._draft(request_id, actor_id)
            cards = list((await self.session.scalars(text("""
                SELECT card_id FROM archive_request_items
                WHERE request_id=:id AND status='pending'
            """), {"id": request_id})).all())
            if not cards:
                raise GroupedRequestError("Выберите хотя бы одну карту")
            await self._replace_items(request_id, actor_id, cards)
            await self.session.execute(text("""
                UPDATE archive_requests SET status='submitted',updated_at=now() WHERE id=:id
            """), {"id": request_id})
            await self._event(request_id, actor_id, "archive_request.submitted")

    async def _protected_process(self, *, actor_id, action, request_id, item_id=None, box_id=None, comment="", command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text)') IS NOT NULL"
        )):
            return False
        try:
            async with self.session.begin_nested():
                params = {"actor": actor_id, "action": action, "request": request_id,
                          "item": item_id, "box": box_id, "comment": comment}
                if await self.session.scalar(text(
                    "SELECT to_regprocedure('public.medarchive_grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid)') IS NOT NULL"
                )):
                    key = command_id or uuid4()
                    result = await self.session.scalar(text(
                        "SELECT public.medarchive_grouped_process_command(:actor,:action,:request,:item,:box,:comment,:key,:key)"
                    ), {**params, "key": key})
                    code = "ok" if result["result_code"] == "success" else result["result_code"]
                else:
                    code = await self.session.scalar(text(
                        "SELECT public.medarchive_grouped_process(:actor,:action,:request,:item,:box,:comment)"
                    ), params)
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
        return True

    async def start_processing(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        """Extract all submitted positions in one transaction; no dispatch yet."""
        if await self._protected_process(actor_id=actor_id, action="start", request_id=request_id, command_id=command_id):
            return
        async with self.session.begin_nested():
            await self._actor(actor_id, "archive")
            params = {"id": request_id, "actor": actor_id}
            status = await self.session.scalar(text("""
                SELECT status FROM archive_requests WHERE id=:id FOR UPDATE
            """), params)
            if status != "submitted":
                raise GroupedRequestError("Заявка недоступна для обработки")
            items = (await self.session.execute(text("""
                SELECT id, card_id FROM archive_request_items
                WHERE request_id=:id AND status='pending'
                ORDER BY card_id FOR UPDATE
            """), params)).all()
            if not items:
                raise GroupedRequestError("В заявке нет карт")
            shipping = PostgreSQLShipmentWorkflow(self.session)
            storage = PostgreSQLArchiveWorkflow(self.session)
            for item in items:
                card = (await self.session.execute(text("""
                    SELECT c.status, c.custody_status, c.current_shipment_id, l.kind, l.is_active
                    FROM cards c LEFT JOIN locations l ON l.id=c.current_location_id
                    WHERE c.id=:card FOR UPDATE OF c
                """), {"card": item.card_id})).one_or_none()
                if (card is None or card.status != "active" or card.custody_status != "available"
                        or card.kind != "archive" or not card.is_active or card.current_shipment_id is not None):
                    raise GroupedRequestError("Карта недоступна в архиве")
                membership = (await self.session.execute(text("""
                    SELECT m.id, bc.box_id FROM box_card_memberships m
                    JOIN box_cycles bc ON bc.id=m.box_cycle_id
                    WHERE m.card_id=:card AND m.removed_at IS NULL
                    AND bc.ended_at IS NULL
                """), {"card": item.card_id})).one_or_none()
                if membership is not None:
                    await shipping.remove_card_from_box(
                        box_id=membership.box_id, card_id=item.card_id,
                        actor_id=actor_id, preserve_archive_placement=True, grouped_request_id=request_id,
                    )
                    if await self.session.scalar(text("""
                        SELECT EXISTS (SELECT 1 FROM box_placements p
                        WHERE p.box_id=:box AND p.removed_at IS NULL)
                        AND NOT EXISTS (SELECT 1 FROM box_cycles
                        WHERE box_id=:box AND ended_at IS NULL)
                    """), {"box": membership.box_id}):
                        await storage.remove_box_from_shelf(box_id=membership.box_id, actor_id=actor_id)
                await self.session.execute(text("""
                    UPDATE archive_request_items SET status='extracted',
                    extracted_at=clock_timestamp(), extracted_by=:actor,
                    source_membership_id=:membership, updated_at=clock_timestamp()
                    WHERE id=:item
                """), {"actor": actor_id, "item": item.id,
                       "membership": membership.id if membership else None})
                await self._event(request_id, actor_id, "archive_request.item_extracted")
            await self.session.execute(text("""
                UPDATE archive_requests SET status='processing',updated_at=clock_timestamp()
                WHERE id=:id
            """), params)
            await self._event(request_id, actor_id, "archive_request.processing_started")

    async def _processing_item(self, request_id, item_id, actor_id, statuses):
        await self._actor(actor_id, "archive")
        params = {"id": request_id, "item": item_id}
        status = await self.session.scalar(text("""
            SELECT status FROM archive_requests WHERE id=:id FOR UPDATE
        """), params)
        if status != "processing" or await self.session.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM shipments WHERE request_id=:id)
        """), params):
            raise GroupedRequestError("Обработка заявки закрыта")
        item = (await self.session.execute(text("""
            SELECT id, card_id, status FROM archive_request_items
            WHERE request_id=:id AND id=:item FOR UPDATE
        """), params)).one_or_none()
        if item is None or item.status not in statuses:
            raise GroupedRequestError("Позиция недоступна для операции")
        return item

    async def complete_empty(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        if await self._protected_process(actor_id=actor_id, action="complete_empty", request_id=request_id, command_id=command_id):
            return
        async with self.session.begin_nested():
            await self._actor(actor_id, "archive")
            params = {"id": request_id}
            status = await self.session.scalar(text("SELECT status FROM archive_requests WHERE id=:id FOR UPDATE"), params)
            if status != "processing" or await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM shipments WHERE request_id=:id)
                OR EXISTS (SELECT 1 FROM archive_request_items WHERE request_id=:id
                    AND status NOT IN ('not_found','removed_by_archive','removed_by_central_office'))
                OR NOT EXISTS (SELECT 1 FROM archive_request_items WHERE request_id=:id
                    AND status IN ('not_found','removed_by_archive'))
            """), params):
                raise GroupedRequestError("Заявка не может быть завершена без отправления")
            await self._finish_if_no_extracted(request_id, actor_id)

    async def _finish_if_no_extracted(self, request_id, actor_id):
        params = {"id": request_id}
        if not await self.session.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM archive_request_items
            WHERE request_id=:id AND status NOT IN
            ('not_found','removed_by_archive','removed_by_central_office'))
        """), params):
            await self.session.execute(text("""
                UPDATE archive_requests SET status='completed',updated_at=clock_timestamp()
                WHERE id=:id
            """), params)
            await self.session.execute(text("""
                UPDATE archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                WHERE request_id=:id AND reservation_active
            """), params)
            await self._event(request_id, actor_id, "archive_request.completed")

    async def remove_item(self, *, request_id: UUID, item_id: UUID, actor_id: UUID,
                          target_box_id: UUID, comment: str = "", command_id: UUID | None = None):
        if await self._protected_process(actor_id=actor_id, action="remove", request_id=request_id, item_id=item_id, box_id=target_box_id, comment=comment, command_id=command_id):
            return
        async with self.session.begin_nested():
            item = await self._processing_item(request_id, item_id, actor_id, ("extracted",))
            params = {"id": request_id, "item": item_id, "actor": actor_id}
            prior = await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM domain_events WHERE aggregate_id=:id
                AND event_type='archive_request.item_removed_by_archive'
                AND payload->>'item_id'=:item_text)
            """), {**params, "item_text": str(item_id)})
            comment = comment.strip()
            if not prior and not comment:
                raise GroupedRequestError("Укажите комментарий")
            await PostgreSQLShipmentWorkflow(self.session).add_card_to_box(
                box_id=target_box_id, card_id=item.card_id, actor_id=actor_id,
                grouped_request_id=request_id)
            await self.session.execute(text("""
                UPDATE archive_request_items SET status='removed_by_archive',
                    resolved_at=clock_timestamp(),resolved_by=:actor,
                    returned_membership_id=(SELECT id FROM box_card_memberships
                        WHERE card_id=:card AND removed_at IS NULL),updated_at=clock_timestamp()
                WHERE id=:item
            """), {**params, "card": item.card_id})
            await self._event(request_id, actor_id, "archive_request.item_removed_by_archive",
                              {"item_id": str(item_id), "card_id": str(item.card_id),
                               "comment": comment, "box_id": str(target_box_id)})

    async def restore_item(self, *, request_id: UUID, item_id: UUID, actor_id: UUID,
                           source_box_id: UUID, command_id: UUID | None = None):
        if await self._protected_process(actor_id=actor_id, action="restore", request_id=request_id, item_id=item_id, box_id=source_box_id, command_id=command_id):
            return
        async with self.session.begin_nested():
            item = await self._processing_item(request_id, item_id, actor_id,
                                               ("not_found", "removed_by_archive"))
            membership_id = await self.session.scalar(text("""
                SELECT m.id FROM box_card_memberships m
                JOIN box_cycles bc ON bc.id=m.box_cycle_id
                WHERE m.card_id=:card AND bc.box_id=:box
                AND m.removed_at IS NULL AND bc.ended_at IS NULL
            """), {"card": item.card_id, "box": source_box_id})
            if membership_id is None:
                raise GroupedRequestError("Карта не найдена в указанной коробке")
            await PostgreSQLShipmentWorkflow(self.session).remove_card_from_box(
                box_id=source_box_id, card_id=item.card_id, actor_id=actor_id,
                preserve_archive_placement=True, grouped_request_id=request_id)
            if await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM box_placements WHERE box_id=:box AND removed_at IS NULL)
                AND NOT EXISTS (SELECT 1 FROM box_cycles WHERE box_id=:box AND ended_at IS NULL)
            """), {"box": source_box_id}):
                await PostgreSQLArchiveWorkflow(self.session).remove_box_from_shelf(
                    box_id=source_box_id, actor_id=actor_id)
            await self.session.execute(text("""
                UPDATE archive_request_items SET status='extracted',
                    extracted_at=clock_timestamp(),extracted_by=:actor,
                    source_membership_id=:membership,returned_membership_id=NULL,
                    resolved_at=NULL,resolved_by=NULL,updated_at=clock_timestamp()
                WHERE id=:item
            """), {"item": item_id, "actor": actor_id, "membership": membership_id})
            await self._event(request_id, actor_id, "archive_request.item_result_corrected",
                              {"item_id": str(item_id), "card_id": str(item.card_id),
                               "previous_status": item.status, "new_status": "extracted",
                               "membership_id": str(membership_id)})

    async def _protected_fulfill(self, *, actor_id, action, request_id=None, shipment_id=None, courier_id=None, item_ids=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid,uuid[])') IS NOT NULL"
        )):
            return None
        params = {"actor": actor_id, "action": action, "request": request_id, "ship": shipment_id,
                  "courier": courier_id, "items": list(item_ids or [])}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid[],uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid4()
            result = await self.session.scalar(text(
                "SELECT public.medarchive_grouped_fulfill_command(:actor,:action,:request,:ship,:courier,CAST(:items AS uuid[]),:key,:key)"
            ), {**params, "key": key})
            code = "ok" if result["result_code"] == "success" else result["result_code"]
            sid = UUID(result["result_payload"]["shipment_id"]) if code == "ok" else None
        else:
            row = (await self.session.execute(text(
                "SELECT * FROM public.medarchive_grouped_fulfill(:actor,:action,:request,:ship,:courier,CAST(:items AS uuid[]))"
            ), params)).one()
            code, sid = row.result_code, row.shipment_id
        if code != "ok":
            raise GroupedRequestError({
                "scope": "Недостаточно прав",
                "author": "Черновик доступен только его автору",
                "processing": "Сначала завершите обработку всех позиций",
                "empty": "Нет карт для передачи",
                "courier": "Выберите активного курьера",
                "selection": "Выбранная карта недоступна для получения",
                "card": "Карта недоступна для операции",
            }.get(code, "Отправление недоступно"))
        return sid

    async def create_fulfillment_draft(self, *, request_id: UUID, actor_id: UUID,
                                       courier_id: UUID, command_id: UUID | None = None) -> UUID:
        """Build the one immutable manifest from all extracted positions."""
        protected = await self._protected_fulfill(actor_id=actor_id, action="create", request_id=request_id, courier_id=courier_id, command_id=command_id)
        if protected is not None:
            return protected
        async with self.session.begin_nested():
            await self._actor(actor_id, "archive")
            params = {"id": request_id, "actor": actor_id, "courier": courier_id}
            status = await self.session.scalar(text("""
                SELECT status FROM archive_requests WHERE id=:id FOR UPDATE
            """), params)
            if status != "processing" or await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM shipments WHERE request_id=:id)
            """), params):
                raise GroupedRequestError("Отправление недоступно для создания")
            items = (await self.session.execute(text("""
                SELECT id, card_id, status FROM archive_request_items
                WHERE request_id=:id AND status<>'removed_by_central_office'
                ORDER BY card_id FOR UPDATE
            """), params)).all()
            if any(i.status not in ("extracted", "not_found", "removed_by_archive") for i in items):
                raise GroupedRequestError("Сначала завершите обработку всех позиций")
            extracted = [i for i in items if i.status == "extracted"]
            if not extracted:
                raise GroupedRequestError("Нет карт для передачи")
            courier_name = await self.session.scalar(text("""
                SELECT full_name FROM couriers WHERE id=:courier AND is_active FOR UPDATE
            """), params)
            if courier_name is None:
                raise GroupedRequestError("Выберите активного курьера")
            archive = await self.session.scalar(text("""
                SELECT id FROM locations WHERE kind='archive' AND is_active
            """))
            central = await self.session.scalar(text("""
                SELECT id FROM locations WHERE kind='central_office' AND is_active
            """))
            if archive is None or central is None:
                raise GroupedRequestError("Локации не настроены")
            for item in extracted:
                card = (await self.session.execute(text("""
                    SELECT status,custody_status,current_location_id,current_shipment_id
                    FROM cards WHERE id=:card FOR UPDATE
                """), {"card": item.card_id})).one_or_none()
                if (card is None or card.status != "active" or card.custody_status != "available"
                        or card.current_location_id != archive or card.current_shipment_id is not None
                        or await self.session.scalar(text("""
                            SELECT EXISTS (SELECT 1 FROM box_card_memberships
                                WHERE card_id=:card AND removed_at IS NULL)
                            OR EXISTS (SELECT 1 FROM card_placements
                                WHERE card_id=:card AND removed_at IS NULL)
                            OR EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments s
                                ON s.id=sc.shipment_id WHERE sc.card_id=:card
                                AND s.status IN ('draft','in_transit','partially_received'))
                        """), {"card": item.card_id})):
                    raise GroupedRequestError("Карта не готова к передаче")
            shipment_id = await self.session.scalar(text("""
                INSERT INTO shipments(from_location_id,to_location_id,courier_id,issued_by,request_id)
                VALUES (:archive,:central,:courier,:actor,:id) RETURNING id
            """), {**params, "archive": archive, "central": central})
            await self.session.execute(text("""
                INSERT INTO grouped_fulfillment_courier_snapshot(shipment_id,courier_name)
                VALUES (:shipment,:name)
            """), {"shipment": shipment_id, "name": courier_name})
            for item in extracted:
                await self.session.execute(text("""
                    INSERT INTO shipment_cards(shipment_id,card_id,request_item_id)
                    VALUES (:shipment,:card,:item)
                """), {"shipment": shipment_id, "card": item.card_id, "item": item.id})
            await self.session.execute(text("""
                INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES ('shipment.draft_created','shipment',:shipment,:actor,CAST(:payload AS jsonb))
            """), {"shipment": shipment_id, "actor": actor_id, "payload": json.dumps({
                "request_id": str(request_id), "courier_id": str(courier_id),
                "courier_name": courier_name,
                "items": [{"item_id": str(i.id), "card_id": str(i.card_id)} for i in extracted],
            })})
        return shipment_id

    async def _fulfillment_draft(self, shipment_id, actor_id):
        await self._actor(actor_id, "archive")
        params = {"shipment": shipment_id}
        parent = await self.session.scalar(text("""
            SELECT request_id FROM shipments WHERE id=:shipment
        """), params)
        if parent is None or await self.session.scalar(text("""
            SELECT status FROM archive_requests WHERE id=:id FOR UPDATE
        """), {"id": parent}) != "processing":
            raise GroupedRequestError("Отправление недоступно")
        shipment = (await self.session.execute(text("""
            SELECT id,request_id,status,issued_by,courier_id,from_location_id
            FROM shipments WHERE id=:shipment FOR UPDATE
        """), params)).one_or_none()
        if shipment is None or shipment.status != "draft" or shipment.issued_by != actor_id:
            raise GroupedRequestError("Черновик доступен только его автору")
        return shipment

    async def change_fulfillment_courier(self, *, shipment_id: UUID,
                                         actor_id: UUID, courier_id: UUID, command_id: UUID | None = None):
        if await self._protected_fulfill(actor_id=actor_id, action="courier", shipment_id=shipment_id, courier_id=courier_id, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            await self._fulfillment_draft(shipment_id, actor_id)
            name = await self.session.scalar(text("""
                SELECT full_name FROM couriers WHERE id=:courier AND is_active FOR UPDATE
            """), {"courier": courier_id})
            if name is None:
                raise GroupedRequestError("Выберите активного курьера")
            await self.session.execute(text("""
                UPDATE shipments SET courier_id=:courier WHERE id=:shipment
            """), {"shipment": shipment_id, "courier": courier_id})
            # Current assignment snapshot is stored separately from the immutable
            # draft manifest event; no separate reassignment history is written.
            await self.session.execute(text("""
                INSERT INTO grouped_fulfillment_courier_snapshot(shipment_id,courier_name)
                VALUES (:shipment,:name)
                ON CONFLICT (shipment_id) DO UPDATE SET courier_name=EXCLUDED.courier_name
            """), {"shipment": shipment_id, "name": name})

    async def handover(self, *, shipment_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        if await self._protected_fulfill(actor_id=actor_id, action="handover", shipment_id=shipment_id, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            shipment = await self._fulfillment_draft(shipment_id, actor_id)
            params = {"shipment": shipment_id, "id": shipment.request_id, "actor": actor_id}
            items = (await self.session.execute(text("""
                SELECT id,card_id,status FROM archive_request_items
                WHERE request_id=:id AND status<>'removed_by_central_office'
                ORDER BY card_id FOR UPDATE
            """), params)).all()
            if any(i.status not in ("extracted","not_found","removed_by_archive") for i in items):
                raise GroupedRequestError("Обработка не завершена")
            extracted = [i for i in items if i.status == "extracted"]
            manifest = (await self.session.execute(text("""
                SELECT request_item_id,card_id FROM shipment_cards WHERE shipment_id=:shipment
            """), params)).all()
            if not extracted or {(i.id,i.card_id) for i in extracted} != {
                (m.request_item_id,m.card_id) for m in manifest
            }:
                raise GroupedRequestError("Состав отправления не совпадает с заявкой")
            for item in extracted:
                card = (await self.session.execute(text("""
                    SELECT status,custody_status,current_location_id,current_shipment_id
                    FROM cards WHERE id=:card FOR UPDATE
                """), {"card": item.card_id})).one_or_none()
                if (card is None or card.status != "active" or card.custody_status != "available"
                        or card.current_location_id != shipment.from_location_id
                        or card.current_shipment_id is not None
                        or await self.session.scalar(text("""
                            SELECT EXISTS (SELECT 1 FROM box_card_memberships WHERE card_id=:card AND removed_at IS NULL)
                            OR EXISTS (SELECT 1 FROM card_placements WHERE card_id=:card AND removed_at IS NULL)
                        """), {"card": item.card_id})):
                    raise GroupedRequestError("Карта не готова к передаче")
            name = await self.session.scalar(text("""
                SELECT courier_name FROM grouped_fulfillment_courier_snapshot WHERE shipment_id=:shipment
            """), params)
            if name is None:
                raise GroupedRequestError("Отсутствует снимок назначения курьера")
            await self.session.execute(text("""
                UPDATE shipments SET status='in_transit',handed_over_at=clock_timestamp()
                WHERE id=:shipment
            """), params)
            await self.session.execute(text("""
                UPDATE archive_request_items SET status='issued_pending_receipt',updated_at=clock_timestamp()
                WHERE request_id=:id AND status='extracted'
            """), params)
            await self.session.execute(text("""
                UPDATE cards SET current_location_id=NULL,current_shipment_id=:shipment,
                    updated_at=clock_timestamp()
                WHERE id IN (SELECT card_id FROM shipment_cards WHERE shipment_id=:shipment)
            """), params)
            await self.session.execute(text("""
                INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES ('shipment.handed_over','shipment',:shipment,:actor,CAST(:payload AS jsonb))
            """), {**params, "payload": json.dumps({
                "request_id": str(shipment.request_id), "courier_id": str(shipment.courier_id),
                "courier_name": name, "courier_full_name": name,
                "card_ids": [str(i.card_id) for i in extracted],
            })})

    async def confirm_item_receipt(self, *, shipment_id: UUID, actor_id: UUID, item_id: UUID, command_id: UUID | None = None):
        await self.confirm_bulk_receipt(shipment_id=shipment_id, actor_id=actor_id,
                                        item_ids=[item_id], command_id=command_id)

    async def confirm_bulk_receipt(self, *, shipment_id: UUID, actor_id: UUID,
                                   item_ids: list[UUID], command_id: UUID | None = None):
        """Receive only selected cards; close the parent after the final receipt."""
        if not item_ids or len(item_ids) != len(set(item_ids)):
            raise GroupedRequestError("Выберите карты без повторов")
        if await self._protected_fulfill(actor_id=actor_id, action="receive", shipment_id=shipment_id, item_ids=item_ids, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            await self._actor(actor_id, "central_office")
            params = {"shipment": shipment_id, "actor": actor_id}
            parent = await self.session.scalar(text("""
                SELECT request_id FROM shipments WHERE id=:shipment
            """), params)
            if parent is None or await self.session.scalar(text("""
                SELECT status FROM archive_requests WHERE id=:id FOR UPDATE
            """), {"id": parent}) != "processing":
                raise GroupedRequestError("Отправление недоступно для получения")
            shipment = (await self.session.execute(text("""
                SELECT s.status,s.to_location_id,l.kind,l.is_active FROM shipments s
                JOIN locations l ON l.id=s.to_location_id
                WHERE s.id=:shipment FOR UPDATE OF s
            """), params)).one_or_none()
            if (shipment is None or shipment.status not in ("in_transit","partially_received")
                    or shipment.kind != "central_office" or not shipment.is_active):
                raise GroupedRequestError("Отправление недоступно для получения")
            rows = (await self.session.execute(text("""
                SELECT i.id,i.card_id,i.status,sc.received_at
                FROM archive_request_items i JOIN shipment_cards sc
                    ON sc.request_item_id=i.id AND sc.card_id=i.card_id
                WHERE i.request_id=:id AND sc.shipment_id=:shipment
                ORDER BY i.card_id FOR UPDATE OF i,sc
            """), {**params, "id": parent})).all()
            selected = [r for r in rows if r.id in item_ids]
            if len(selected) != len(item_ids) or any(
                r.status != "issued_pending_receipt" or r.received_at is not None for r in selected
            ):
                raise GroupedRequestError("Выбранная карта недоступна для получения")
            for row in selected:
                card = (await self.session.execute(text("""
                    SELECT status,current_shipment_id,current_location_id FROM cards
                    WHERE id=:card FOR UPDATE
                """), {"card": row.card_id})).one_or_none()
                if (card is None or card.status != "active"
                        or card.current_shipment_id != shipment_id or card.current_location_id is not None):
                    raise GroupedRequestError("Карта не находится в отправлении")
            for row in selected:
                q = {**params, "card": row.card_id, "item": row.id,
                     "destination": shipment.to_location_id}
                await self.session.execute(text("""
                    UPDATE shipment_cards SET received_at=clock_timestamp(),received_by=:actor
                    WHERE shipment_id=:shipment AND card_id=:card
                """), q)
                await self.session.execute(text("""
                    UPDATE cards SET current_location_id=:destination,current_shipment_id=NULL,
                        updated_at=clock_timestamp() WHERE id=:card
                """), q)
                await self.session.execute(text("""
                    UPDATE archive_request_items SET status='completed',
                        resolved_at=clock_timestamp(),resolved_by=:actor,updated_at=clock_timestamp()
                    WHERE id=:item
                """), q)
                await self._event(parent, actor_id, "archive_request.item_received",
                                  {"item_id": str(row.id), "card_id": str(row.card_id),
                                   "shipment_id": str(shipment_id)})
            remaining = await self.session.scalar(text("""
                SELECT count(*) FROM shipment_cards
                WHERE shipment_id=:shipment AND received_at IS NULL
            """), params)
            if remaining:
                await self.session.execute(text("""
                    UPDATE shipments SET status='partially_received' WHERE id=:shipment
                """), params)
            else:
                await self.session.execute(text("""
                    UPDATE shipments SET status='received',received_at=clock_timestamp(),
                        received_by=:actor WHERE id=:shipment
                """), params)
                await self.session.execute(text("""
                    UPDATE archive_requests SET status='completed',updated_at=clock_timestamp()
                    WHERE id=:id
                """), {"id": parent})
                await self.session.execute(text("""
                    UPDATE archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                    WHERE request_id=:id AND reservation_active
                """), {"id": parent})
                await self.session.execute(text("""
                    INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES ('shipment.received','shipment',:shipment,:actor,CAST(:payload AS jsonb))
                """), {**params, "payload": json.dumps({"request_id": str(parent)})})
                await self._event(parent, actor_id, "archive_request.completed")

    async def mark_not_found(self, *, request_id: UUID, item_id: UUID, actor_id: UUID,
                             comment: str = "", command_id: UUID | None = None):
        """Record a missing card without requiring a reason catalog or changing storage."""
        if await self._protected_process(actor_id=actor_id, action="not_found", request_id=request_id, item_id=item_id, comment=comment, command_id=command_id):
            return
        async with self.session.begin_nested():
            item = await self._processing_item(request_id, item_id, actor_id, ("extracted",))
            await self.session.execute(text("""
                UPDATE archive_request_items SET status='not_found',
                    resolved_at=clock_timestamp(),resolved_by=:actor,updated_at=clock_timestamp()
                WHERE id=:item
            """), {"item": item_id, "actor": actor_id})
            payload = {"item_id": str(item_id), "card_id": str(item.card_id)}
            if comment.strip():
                payload["comment"] = comment.strip()
            await self._event(request_id, actor_id, "archive_request.item_marked_not_found", payload)

    async def cancel(self, *, request_id: UUID, actor_id: UUID, reason: str = "",
                     return_boxes: dict[UUID, UUID] | None = None, command_id: UUID | None = None):
        """Cancel the whole request before handover, returning extracted cards."""
        if await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_grouped_cancel(uuid,uuid,text,jsonb)') IS NOT NULL"
        )):
            try:
                async with self.session.begin_nested():
                    params = {"actor": actor_id, "request": request_id, "reason": reason,
                              "boxes": json.dumps({str(k): str(v) for k,v in (return_boxes or {}).items()})}
                    if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_cancel_command(uuid,uuid,text,jsonb,uuid,uuid)') IS NOT NULL")):
                        key = command_id or uuid4()
                        result = await self.session.scalar(text(
                            "SELECT public.medarchive_grouped_cancel_command(:actor,:request,:reason,CAST(:boxes AS jsonb),:key,:key)"
                        ), {**params, "key": key})
                        code = "ok" if result["result_code"] == "success" else result["result_code"]
                    else:
                        code = await self.session.scalar(text(
                            "SELECT public.medarchive_grouped_cancel(:actor,:request,:reason,CAST(:boxes AS jsonb))"
                        ), params)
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
            return
        async with self.session.begin_nested():
            params = {"id": request_id, "actor": actor_id}
            role = await self.session.scalar(text("""
                SELECT role FROM users WHERE id=:actor AND is_active FOR UPDATE
            """), params)
            parent = (await self.session.execute(text("""
                SELECT status,requested_by FROM archive_requests WHERE id=:id FOR UPDATE
            """), params)).one_or_none()
            if parent is None or parent.status not in ("draft","submitted","processing"):
                raise GroupedRequestError("Заявка недоступна для отмены")
            if parent.status == "draft":
                if role != "central_office" or parent.requested_by != actor_id:
                    raise GroupedRequestError("Отменить черновик может только автор")
            elif role != "archive" or not reason.strip():
                raise GroupedRequestError("Отмена доступна архиву с указанием причины")
            shipment = (await self.session.execute(text("""
                SELECT id,status,handed_over_at FROM shipments WHERE request_id=:id FOR UPDATE
            """), params)).one_or_none()
            if shipment is not None and (shipment.status != "draft" or shipment.handed_over_at is not None):
                raise GroupedRequestError("После передачи отмена невозможна")
            items = (await self.session.execute(text("""
                SELECT i.id,i.card_id,i.status,bc.box_id AS source_box_id
                FROM archive_request_items i
                LEFT JOIN box_card_memberships m ON m.id=i.source_membership_id
                LEFT JOIN box_cycles bc ON bc.id=m.box_cycle_id
                WHERE i.request_id=:id AND i.reservation_active
                ORDER BY i.card_id FOR UPDATE OF i
            """), params)).all()
            # Cancel the draft first within the same savepoint so the existing
            # packing service does not reject its own active manifest.
            if shipment is not None:
                await self.session.execute(text("""
                    UPDATE shipments SET status='cancelled',cancelled_by=:actor,
                        cancelled_at=clock_timestamp() WHERE id=:shipment
                """), {**params, "shipment": shipment.id})
                await self.session.execute(text("""
                    INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES ('shipment.cancelled','shipment',:shipment,:actor,CAST(:payload AS jsonb))
                """), {**params, "shipment": shipment.id,
                       "payload": json.dumps({"request_id": str(request_id), "reason": reason.strip()})})
            shipping = PostgreSQLShipmentWorkflow(self.session)
            for item in items:
                if item.status == "extracted":
                    box_id = (return_boxes or {}).get(item.id, item.source_box_id)
                    if box_id is None:
                        raise GroupedRequestError("Укажите коробку для возврата карты")
                    await shipping.add_card_to_box(box_id=box_id, card_id=item.card_id, actor_id=actor_id,
                                                   grouped_request_id=request_id)
                    await self.session.execute(text("""
                        UPDATE archive_request_items SET returned_membership_id=(
                            SELECT id FROM box_card_memberships WHERE card_id=:card AND removed_at IS NULL
                        ) WHERE id=:item
                    """), {"card": item.card_id, "item": item.id})
                if item.status in ("pending","extracted"):
                    await self.session.execute(text("""
                        UPDATE archive_request_items SET status='cancelled',
                            resolved_at=clock_timestamp(),resolved_by=:actor,updated_at=clock_timestamp()
                        WHERE id=:item
                    """), {**params, "item": item.id})
            await self.session.execute(text("""
                UPDATE archive_requests SET status='cancelled',updated_at=clock_timestamp()
                WHERE id=:id
            """), params)
            await self.session.execute(text("""
                UPDATE archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                WHERE request_id=:id AND reservation_active
            """), params)
            await self._event(request_id, actor_id, "archive_request.cancelled",
                              {"reason": reason.strip()} if parent.status != "draft" else {})
