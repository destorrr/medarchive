"""Central-office workflow for cards temporarily held by external organizations."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from medarchive.services.postgresql_reservations import has_grouped_reservation

from medarchive.adapters.postgresql.models import (
    BoxCardMembership,
    Card,
    DomainEvent,
    Location,
    User,
)


class CardCustodyWorkflowError(ValueError):
    """An external-custody transition violates a business rule."""


class PostgreSQLCardCustodyWorkflow:
    """Track external custody without changing the card's Central Office balance."""

    EXTERNAL_STATES = {
        "at_court",
        "at_insurance",
        "at_external_organization",
    }

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _protected_transition(self, *, card_id, actor_id, state, organization=None, comment=None, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_external_custody(uuid,uuid,text,text,text)') IS NOT NULL"
        )):
            if await self.session.scalar(text(
                "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
            )):
                raise RuntimeError("I10 custody command migration is required")
            return None
        params = {"actor":actor_id,"card":card_id,"state":state,"organization":organization,"comment":comment}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_external_custody_command(uuid,uuid,text,text,text,uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid.uuid4()
            envelope = await self.session.scalar(text("SELECT public.medarchive_external_custody_command(:actor,:card,:state,:organization,:comment,:key,:key)"),{**params,"key":key})
            result = "ok" if envelope["result_code"] == "success" else envelope["result_code"]
        else:
            result = await self.session.scalar(text("SELECT public.medarchive_external_custody(:actor,:card,:state,:organization,:comment)"),params)
        if result == "ok":
            return await self.session.get(Card, card_id, populate_existing=True)
        errors = {
            "forbidden": "Операция доступна только сотруднику центрального офиса",
            "invalid_state": "Неизвестный тип внешней передачи",
            "organization": "Укажите суд, страховую или другую организацию",
            "unavailable": "Карта не найдена или недоступна",
            "balance": "Карта не находится на балансе центрального офиса",
            "reserved": "На карту есть незавершённая заявка",
            "location": "Операция доступна только для карт на балансе ЦО",
            "writeoff": "На карту есть незавершённый запрос на списание",
            "already_external": "Карта уже передана во внешнюю организацию",
            "packed": "Сначала извлеките карту из коробки",
            "shipment": "Карта включена в активное отправление",
            "already_available": "Карта не отмечена как находящаяся во внешней организации",
        }
        raise CardCustodyWorkflowError(errors.get(result, "Операция отклонена"))

    async def mark_external(
        self,
        *,
        card_id: uuid.UUID,
        actor_id: uuid.UUID,
        custody_status: str,
        organization: str,
        comment: str | None = None,
        command_id: uuid.UUID | None = None,
    ) -> Card:
        if custody_status not in self.EXTERNAL_STATES:
            raise CardCustodyWorkflowError("Неизвестный тип внешней передачи")
        protected = await self._protected_transition(card_id=card_id, actor_id=actor_id,
            state=custody_status, organization=organization.strip(), comment=(comment or "").strip(), command_id=command_id)
        if protected is not None:
            return protected
        actor = await self._central_office_actor(actor_id)
        if custody_status not in self.EXTERNAL_STATES:
            raise CardCustodyWorkflowError("Неизвестный тип внешней передачи")
        organization = organization.strip()
        if not organization:
            raise CardCustodyWorkflowError("Укажите суд, страховую или другую организацию")

        card = await self._lock_card(card_id)
        await self._assert_available_at_central_office(card)
        now = datetime.now(timezone.utc)
        card.custody_status = custody_status
        card.external_organization = organization
        card.external_comment = (comment or "").strip() or None
        card.external_since = now
        card.updated_at = now
        await self.session.flush()
        await self._event("card.external_custody_started", card, actor, {
            "custody_status": custody_status,
            "organization": organization,
            "comment": card.external_comment,
            "external_since": now.isoformat(),
            "balance_location_id": str(card.current_location_id),
        })
        return card

    async def return_to_central_office(
        self,
        *,
        card_id: uuid.UUID,
        actor_id: uuid.UUID,
        comment: str | None = None,
        command_id: uuid.UUID | None = None,
    ) -> Card:
        protected = await self._protected_transition(card_id=card_id, actor_id=actor_id,
            state="available", comment=(comment or "").strip(), command_id=command_id)
        if protected is not None:
            return protected
        actor = await self._central_office_actor(actor_id)
        card = await self._lock_card(card_id)
        await self._assert_available_at_central_office(card, allow_external=True)
        if card.custody_status == "available":
            raise CardCustodyWorkflowError("Карта не отмечена как находящаяся во внешней организации")

        previous = {
            "custody_status": card.custody_status,
            "organization": card.external_organization,
            "comment": card.external_comment,
            "external_since": card.external_since.isoformat() if card.external_since else None,
        }
        now = datetime.now(timezone.utc)
        card.custody_status = "available"
        card.external_organization = None
        card.external_comment = (comment or "").strip() or None
        card.external_since = None
        card.updated_at = now
        await self.session.flush()
        await self._event("card.external_custody_returned", card, actor, {
            "previous_external_custody": previous,
            "return_comment": card.external_comment,
            "returned_at": now.isoformat(),
            "balance_location_id": str(card.current_location_id),
        })
        return card

    async def _central_office_actor(self, actor_id: uuid.UUID) -> User:
        actor = await self.session.scalar(select(User).where(User.id == actor_id).with_for_update())
        if actor is None or not actor.is_active or actor.role != "central_office":
            raise CardCustodyWorkflowError("Операция доступна только сотруднику центрального офиса")
        return actor

    async def _lock_card(self, card_id: uuid.UUID) -> Card:
        card = await self.session.scalar(
            select(Card).where(Card.id == card_id).with_for_update()
        )
        if card is None or card.status != "active":
            raise CardCustodyWorkflowError("Карта не найдена или недоступна")
        return card

    async def _assert_available_at_central_office(
        self, card: Card, *, allow_external: bool = False
    ) -> None:
        if card.current_location_id is None or card.current_shipment_id is not None:
            raise CardCustodyWorkflowError("Карта не находится на балансе центрального офиса")
        if await has_grouped_reservation(self.session, card.id):
            raise CardCustodyWorkflowError("На карту есть незавершённая заявка")
        location = await self.session.get(Location, card.current_location_id)
        if location is None or location.kind != "central_office" or not location.is_active:
            raise CardCustodyWorkflowError("Операция доступна только для карт на балансе ЦО")
        if not allow_external and await self.session.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM card_writeoff_requests
                WHERE card_id=:card AND status IN ('submitted','processing'))
        """), {"card": card.id}):
            raise CardCustodyWorkflowError("На карту есть незавершённый запрос на списание")
        if not allow_external and card.custody_status != "available":
            raise CardCustodyWorkflowError("Карта уже передана во внешнюю организацию")
        if await self.session.scalar(
            select(BoxCardMembership.id)
            .where(
                BoxCardMembership.card_id == card.id,
                BoxCardMembership.removed_at.is_(None),
            )
            .limit(1)
        ) is not None:
            raise CardCustodyWorkflowError("Сначала извлеките карту из коробки")
        if await self.session.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                WHERE sc.card_id=:card AND s.status IN ('draft','in_transit','partially_received')
                  AND sc.received_at IS NULL
            )
        """), {"card": card.id}):
            raise CardCustodyWorkflowError("Карта включена в активное отправление")

    async def _event(
        self, event_type: str, card: Card, actor: User, payload: dict
    ) -> None:
        self.session.add(DomainEvent(
            event_type=event_type,
            aggregate_type="card",
            aggregate_id=card.id,
            actor_user_id=actor.id,
            payload=payload,
        ))
        await self.session.flush()
