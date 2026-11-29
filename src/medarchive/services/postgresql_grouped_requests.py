"""Grouped P09 draft commands for the coordinated target-schema switch.

The caller owns the transaction. Do not wire to legacy request routes.
"""
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class GroupedRequestError(ValueError):
    pass


class PostgreSQLGroupedRequests:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _actor(self, actor_id: UUID):
        actor = await self.session.scalar(text("""
            SELECT id FROM users WHERE id=:actor AND role='central_office'
            AND is_active FOR UPDATE
        """), {"actor": actor_id})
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

    async def _event(self, request_id: UUID, actor_id: UUID, name: str):
        await self.session.execute(text("""
            INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,actor_user_id)
            VALUES (:name,'archive_request',:id,:actor)
        """), {"name": name, "id": request_id, "actor": actor_id})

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

    async def create_draft(self, *, actor_id: UUID, card_ids: list[UUID]) -> UUID:
        async with self.session.begin_nested():
            await self._actor(actor_id)
            request_id = await self.session.scalar(text("""
                INSERT INTO archive_requests(requested_by,status)
                VALUES (:actor,'draft') RETURNING id
            """), {"actor": actor_id})
            await self._event(request_id, actor_id, "archive_request.created")
            await self._replace_items(request_id, actor_id, card_ids)
        return request_id

    async def edit_draft(self, *, request_id: UUID, actor_id: UUID, card_ids: list[UUID]):
        async with self.session.begin_nested():
            await self._draft(request_id, actor_id)
            await self._replace_items(request_id, actor_id, card_ids)

    async def submit(self, *, request_id: UUID, actor_id: UUID):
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
