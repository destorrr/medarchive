"""I08 writeoff request initiation and review; caller owns the transaction."""
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import AdminSecurityAudit, DomainEvent
from medarchive.services.postgresql_reservations import has_grouped_reservation


class CardWriteoffError(ValueError):
    pass


class PostgreSQLCardWriteoffRequests:
    REASONS = frozenset({"lost", "damaged", "other"})

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _actor(self, actor_id: UUID, role: str):
        actor = (await self.session.execute(text("""
            SELECT id, full_name FROM users
            WHERE id=:actor AND role=:role AND is_active FOR UPDATE
        """), {"actor": actor_id, "role": role})).one_or_none()
        if actor is None:
            raise CardWriteoffError("Недостаточно прав")
        return actor

    async def _request(self, request_id: UUID):
        row = (await self.session.execute(text("""
            SELECT id, card_id, status FROM card_writeoff_requests
            WHERE id=:id FOR UPDATE
        """), {"id": request_id})).one_or_none()
        if row is None:
            raise CardWriteoffError("Запрос на списание не найден")
        return row

    async def _event(self, request_id, card_id, actor, state, **details):
        self.session.add(DomainEvent(
            event_type=f"card_writeoff_request.{state}",
            aggregate_type="card_writeoff_request",
            aggregate_id=request_id,
            actor_user_id=actor.id,
            payload={"card_id": str(card_id), "actor_name": actor.full_name,
                     "status": state, **details},
        ))
        await self.session.flush()

    async def _protected(self, *, actor_id, action, request_id=None, card_id=None, reason=None, comment=None, role=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_writeoff(uuid,text,uuid,uuid,text,text,text)') IS NOT NULL"
        )):
            return None
        params = {"actor":actor_id,"action":action,"request":request_id,"card":card_id,"reason":reason,"comment":comment,"role":role}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_writeoff_command(uuid,text,uuid,uuid,text,text,text,uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_writeoff_command(:actor,:action,:request,:card,:reason,:comment,:role,:key,:key)"),{**params,"key":key})
            code = "ok" if result["result_code"] == "success" else result["result_code"]
            rid = UUID(result["result_payload"]["request_id"]) if code=="ok" else None
        else:
            row = (await self.session.execute(text("SELECT * FROM public.medarchive_writeoff(:actor,:action,:request,:card,:reason,:comment,:role)"),params)).one()
            code,rid=row.result_code,row.request_id
        if code != "ok":
            raise CardWriteoffError({
                "scope": "Недостаточно прав",
                "grant": "Нет полномочия на исполнение списания",
                "reason": "Укажите причину",
                "request": "Запрос на списание не найден",
                "state": "Запрос недоступен для операции",
                "card": "Карта недоступна для операции",
                "reserved": "На карту есть незавершённая заявка",
                "conflict": "Карта участвует в другой операции или размещена",
                "original": "Не найден исходный факт списания",
                "retry_confirmation": "Подтвердите устранение причины предыдущего отказа",
            }.get(code, "Операция недоступна"))
        return rid

    async def submit(self, *, actor_id: UUID, card_id: UUID,
                     reason_code: str, comment: str | None = None,
                     rejection_resolved: bool = False, command_id: UUID | None = None) -> UUID:
        if reason_code not in self.REASONS:
            raise CardWriteoffError("Укажите причину списания")
        protected = await self._protected(actor_id=actor_id, action="submit", card_id=card_id, reason=reason_code, comment=comment,
                                          role="rejection_resolved" if rejection_resolved else None, command_id=command_id)
        if protected is not None:
            return protected
        async with self.session.begin_nested():
            actor = await self._actor(actor_id, "central_office")
            card = (await self.session.execute(text("""
                SELECT c.status, c.custody_status, c.current_shipment_id,
                       l.kind, l.is_active
                FROM cards c LEFT JOIN locations l ON l.id=c.current_location_id
                WHERE c.id=:card FOR UPDATE OF c
            """), {"card": card_id})).one_or_none()
            if (card is None or card.status != "active"
                    or card.custody_status != "available"
                    or card.current_shipment_id is not None
                    or card.kind not in ("central_office", "archive")
                    or not card.is_active):
                raise CardWriteoffError("Карта недоступна для списания")
            if await has_grouped_reservation(self.session, card_id):
                raise CardWriteoffError("На карту есть незавершённая заявка")
            if await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM card_writeoff_requests
                    WHERE card_id=:card AND status IN ('submitted','processing'))
                OR EXISTS (SELECT 1 FROM shipment_cards sc
                    JOIN shipments s ON s.id=sc.shipment_id
                    WHERE sc.card_id=:card AND sc.received_at IS NULL
                    AND s.status IN ('draft','in_transit','partially_received'))
                OR EXISTS (SELECT 1 FROM box_card_memberships m
                    WHERE m.card_id=:card AND m.removed_at IS NULL)
                OR EXISTS (SELECT 1 FROM card_placements
                    WHERE card_id=:card AND removed_at IS NULL)
            """), {"card": card_id}):
                raise CardWriteoffError("Карта участвует в другой операции или находится в коробке")
            comment = (comment or "").strip() or None
            request_id = await self.session.scalar(text("""
                INSERT INTO card_writeoff_requests(card_id, requested_by, reason_code, comment)
                VALUES (:card,:actor,:reason,:comment) RETURNING id
            """), {"card": card_id, "actor": actor.id,
                   "reason": reason_code, "comment": comment})
            await self._event(request_id, card_id, actor, "submitted",
                              reason_code=reason_code, comment=comment)
        return request_id

    async def start_processing(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        if await self._protected(actor_id=actor_id, action="start", request_id=request_id, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            actor = await self._actor(actor_id, "archive")
            row = await self._request(request_id)
            if row.status != "submitted":
                raise CardWriteoffError("Запрос недоступен для обработки")
            await self.session.execute(text("""
                UPDATE card_writeoff_requests SET status='processing',
                    processing_by=:actor, processing_at=now()
                WHERE id=:id
            """), {"id": request_id, "actor": actor.id})
            await self._event(request_id, row.card_id, actor, "processing")

    async def cancel(self, *, request_id: UUID, actor_id: UUID,
                     role: str, reason: str, command_id: UUID | None = None):
        reason = reason.strip()
        if not reason or role not in ("central_office", "archive"):
            raise CardWriteoffError("Укажите причину отмены и проверьте полномочия")
        if await self._protected(actor_id=actor_id, action="cancel", request_id=request_id, reason=reason, role=role, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            actor = await self._actor(actor_id, role)
            row = await self._request(request_id)
            expected = "submitted" if role == "central_office" else "processing"
            if row.status != expected:
                raise CardWriteoffError("Запрос недоступен для отмены")
            await self.session.execute(text("""
                UPDATE card_writeoff_requests SET status='cancelled',
                    resolved_by=:actor, resolved_at=now(), resolution_comment=:reason
                WHERE id=:id
            """), {"id": request_id, "actor": actor.id, "reason": reason})
            await self._event(request_id, row.card_id, actor, "cancelled", reason=reason)

    # Minimal closed refusal catalog based on the two approved refusal grounds.
    REJECTION_REASONS = frozenset({"basis_not_confirmed", "operation_conflict"})

    async def reject(self, *, request_id: UUID, actor_id: UUID,
                     reason_code: str, comment: str | None = None, command_id: UUID | None = None):
        if reason_code not in self.REJECTION_REASONS:
            raise CardWriteoffError("Укажите причину отказа")
        if await self._protected(actor_id=actor_id, action="reject", request_id=request_id, reason=reason_code, comment=comment, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            actor = await self._actor(actor_id, "archive")
            row = await self._request(request_id)
            if row.status != "processing":
                raise CardWriteoffError("Запрос недоступен для отказа")
            comment = (comment or "").strip() or None
            await self.session.execute(text("""
                UPDATE card_writeoff_requests SET status='rejected',
                    resolved_by=:actor, resolved_at=now(),
                    resolution_reason_code=:reason, resolution_comment=:comment
                WHERE id=:id
            """), {"id": request_id, "actor": actor.id,
                   "reason": reason_code, "comment": comment})
            await self._event(request_id, row.card_id, actor, "rejected",
                              reason_code=reason_code, comment=comment)

    async def execute(self, *, request_id: UUID, actor_id: UUID, command_id: UUID | None = None):
        if await self._protected(actor_id=actor_id, action="execute", request_id=request_id, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            actor = await self._actor(actor_id, "archive")
            grant = await self.session.scalar(text("""
                SELECT user_id FROM user_permissions
                WHERE user_id=:actor AND permission_code='card_writeoff_execute'
                FOR UPDATE
            """), {"actor": actor.id})
            if grant is None:
                raise CardWriteoffError("Нет полномочия на исполнение списания")
            row = await self._request(request_id)
            if row.status != "processing":
                raise CardWriteoffError("Запрос недоступен для исполнения")
            card = (await self.session.execute(text("""
                SELECT c.status, c.custody_status, c.current_shipment_id,
                       l.kind, l.is_active
                FROM cards c LEFT JOIN locations l ON l.id=c.current_location_id
                WHERE c.id=:card FOR UPDATE OF c
            """), {"card": row.card_id})).one_or_none()
            if (card is None or card.status != "active"
                    or card.custody_status != "available"
                    or card.current_shipment_id is not None
                    or card.kind not in ("central_office", "archive")
                    or not card.is_active):
                raise CardWriteoffError("Карта недоступна для списания")
            if await has_grouped_reservation(self.session, row.card_id):
                raise CardWriteoffError("На карту есть незавершённая заявка")
            if await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM shipment_cards sc
                    JOIN shipments s ON s.id=sc.shipment_id
                    WHERE sc.card_id=:card AND sc.received_at IS NULL
                    AND s.status IN ('draft','in_transit','partially_received'))
                OR EXISTS (SELECT 1 FROM box_card_memberships
                    WHERE card_id=:card AND removed_at IS NULL)
                OR EXISTS (SELECT 1 FROM card_placements
                    WHERE card_id=:card AND removed_at IS NULL)
            """), {"card": row.card_id}):
                raise CardWriteoffError("Карта участвует в другой операции или размещена")
            await self.session.execute(text("""
                UPDATE cards SET status='written_off', updated_at=now()
                WHERE id=:card
            """), {"card": row.card_id})
            await self.session.execute(text("""
                UPDATE card_writeoff_requests SET status='completed',
                    resolved_by=:actor, resolved_at=now() WHERE id=:id
            """), {"id": request_id, "actor": actor.id})
            self.session.add(DomainEvent(
                event_type="card.written_off", aggregate_type="card",
                aggregate_id=row.card_id, actor_user_id=actor.id,
                payload={"request_id": str(request_id), "actor_name": actor.full_name},
            ))
            await self._event(request_id, row.card_id, actor, "completed")

    async def restore(self, *, card_id: UUID, actor_id: UUID, reason: str, command_id: UUID | None = None):
        """P07 direct restoration of an erroneously written-off card."""
        reason = reason.strip()
        if not reason:
            raise CardWriteoffError("Укажите причину восстановления")
        if await self._protected(actor_id=actor_id, action="restore", card_id=card_id, reason=reason, command_id=command_id) is not None:
            return
        async with self.session.begin_nested():
            actor = await self._actor(actor_id, "admin")
            card = (await self.session.execute(text("""
                SELECT c.status, c.custody_status, c.current_location_id,
                       c.current_shipment_id, l.kind, l.is_active
                FROM cards c LEFT JOIN locations l ON l.id=c.current_location_id
                WHERE c.id=:card FOR UPDATE OF c
            """), {"card": card_id})).one_or_none()
            if (card is None or card.status != "written_off"
                    or card.current_shipment_id is not None
                    or card.custody_status != "available"
                    or card.kind not in ("central_office", "archive")
                    or not card.is_active):
                raise CardWriteoffError("Карта недоступна для восстановления")
            if await has_grouped_reservation(self.session, card_id):
                raise CardWriteoffError("На карту есть незавершённая заявка")
            if await self.session.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM card_writeoff_requests
                    WHERE card_id=:card AND status IN ('submitted','processing'))
                OR EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                    WHERE sc.card_id=:card AND sc.received_at IS NULL
                    AND s.status IN ('draft','in_transit','partially_received'))
                OR EXISTS (SELECT 1 FROM box_card_memberships
                    WHERE card_id=:card AND removed_at IS NULL)
                OR EXISTS (SELECT 1 FROM card_placements
                    WHERE card_id=:card AND removed_at IS NULL)
            """), {"card": card_id}):
                raise CardWriteoffError("Карта участвует в другой операции или размещена")
            original = (await self.session.execute(text("""
                SELECT e.id, r.id AS request_id
                FROM domain_events e JOIN card_writeoff_requests r
                  ON r.id::text=e.payload->>'request_id' AND r.card_id=e.aggregate_id
                WHERE e.aggregate_type='card' AND e.aggregate_id=:card
                  AND e.event_type='card.written_off' AND r.status='completed'
                ORDER BY e.id DESC LIMIT 1
            """), {"card": card_id})).one_or_none()
            if original is None:
                raise CardWriteoffError("Не найден исходный факт списания")
            await self.session.execute(text("""
                UPDATE cards SET status='active', updated_at=now() WHERE id=:card
            """), {"card": card_id})
            payload = {"reason": reason, "before": "written_off", "after": "active",
                       "request_id": str(original.request_id),
                       "original_event_id": original.id, "actor_name": actor.full_name}
            self.session.add(DomainEvent(
                event_type="card.restored", aggregate_type="card",
                aggregate_id=card_id, actor_user_id=actor.id,
                correction_of_event_id=original.id, payload=payload,
            ))
            self.session.add(AdminSecurityAudit(
                event_type="admin.card_restored", actor_user_id=actor.id,
                aggregate_type="card", aggregate_id=card_id, payload=payload,
            ))
            await self.session.flush()
