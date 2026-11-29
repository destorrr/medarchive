"""Validate QR payloads and register cards received from the medical system."""

from __future__ import annotations

import json
import uuid
from datetime import date

from sqlalchemy import select, or_, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Card, DomainEvent, Location, Shipment, User


class CardIntakeError(ValueError):
    """A QR payload or card-intake transition is invalid."""


class PostgreSQLCardIntakeService:
    """Validate the agreed QR contract and register a card at its origin branch."""

    QR_VERSION = 1

    def __init__(self, session: AsyncSession):
        self.session = session

    @classmethod
    def parse_payload(cls, payload: str) -> dict:
        try:
            data = json.loads(payload)
        except (TypeError, json.JSONDecodeError) as exc:
            raise CardIntakeError("QR-код не содержит корректный JSON") from exc
        if not isinstance(data, dict):
            raise CardIntakeError("Ожидается JSON-объект медицинской карты")
        if data.get("version") not in (cls.QR_VERSION, str(cls.QR_VERSION)):
            raise CardIntakeError("Неподдерживаемая версия QR-формата")

        card_number = str(data.get("card_number") or "").strip()
        full_name = str(data.get("full_name") or "").strip()
        birth_date_raw = str(data.get("birth_date") or "").strip()
        phone = str(data.get("phone") or "").strip() or None
        if not card_number:
            raise CardIntakeError("В QR-коде отсутствует номер медицинской карты")
        if not full_name:
            raise CardIntakeError("В QR-коде отсутствует ФИО пациента")
        try:
            birth_date = date.fromisoformat(birth_date_raw)
            if birth_date.isoformat() != birth_date_raw:
                raise ValueError("non-canonical date")
        except ValueError as exc:
            raise CardIntakeError(
                "Дата рождения в QR-коде должна быть в формате ГГГГ-ММ-ДД"
            ) from exc
        return {
            "card_number": card_number,
            "full_name": full_name,
            "birth_date": birth_date,
            "phone": phone,
        }

    async def _actor_and_location(self, actor_id: uuid.UUID) -> tuple[User, Location]:
        actor = await self.session.get(User, actor_id)
        if actor is None or not actor.is_active or actor.role != "branch":
            raise CardIntakeError(
                "Регистрировать медицинские карты может только сотрудник филиала"
            )
        if actor.branch_id is None:
            raise CardIntakeError("К учётной записи не привязан филиал")
        # Serialize card registration with branch deactivation and all
        # logistics workflows that mutate this location's inventory.
        location = await self.session.scalar(
            select(Location).where(
                Location.kind == "branch",
                Location.branch_id == actor.branch_id,
                Location.is_active.is_(True),
            ).with_for_update()
        )
        if location is None:
            raise CardIntakeError("Для филиала не настроено активное место хранения")
        return actor, location

    async def inspect_from_qr(
        self, *, payload: str, actor_id: uuid.UUID
    ) -> tuple[dict, Card | None]:
        """Validate and preview a QR without creating a new medical-card row."""
        _actor, location = await self._actor_and_location(actor_id)
        data = self.parse_payload(payload)
        existing = await self.session.scalar(
            select(Card).where(Card.card_number == data["card_number"]).with_for_update()
        )
        if existing is not None:
            if (
                existing.full_name != data["full_name"]
                or existing.date_of_birth != data["birth_date"]
            ):
                raise CardIntakeError(
                    "Номер карты уже зарегистрирован с другими персональными данными"
                )
            if (
                existing.status != "active"
                or existing.current_location_id != location.id
                or existing.current_shipment_id is not None
                or existing.custody_status != "available"
            ):
                raise CardIntakeError(
                    "Карта с таким номером уже зарегистрирована и не находится на балансе этого филиала"
                )
        return data, existing

    async def _protected_registration(self, data: dict, actor_id: uuid.UUID, source: str, confirmed: bool = False, command_id=None):
        if not await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_register_card(uuid,text,text,date,text,text,boolean)') IS NOT NULL"
        )):
            if await self.session.scalar(text(
                "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
            )):
                raise RuntimeError("I10 intake command migration is required")
            return None
        params = {"actor":actor_id,"number":data["card_number"],"name":data["full_name"],
                  "birth":data["birth_date"],"phone":data["phone"],"source":source,"confirmed":confirmed}
        if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)') IS NOT NULL")):
            key = command_id or uuid.uuid4()
            result = await self.session.scalar(text("SELECT public.medarchive_register_card_command(:actor,:number,:name,:birth,:phone,:source,:confirmed,:key,:key)"),{**params,"key":key})
            code = result["result_code"]
            if code == "success":
                payload = result["result_payload"]
                return await self.session.get(Card,uuid.UUID(payload["card_id"]),populate_existing=True), payload["registration_code"] == "created"
        else:
            row = (await self.session.execute(text("SELECT * FROM public.medarchive_register_card(:actor,:number,:name,:birth,:phone,:source,:confirmed)"),params)).one()
            code = row.result_code
            if code in ("created", "existing"):
                return await self.session.get(Card,row.card_id,populate_existing=True), code == "created"
        errors = {
            "invalid": "Укажите номер карты и ФИО пациента",
            "forbidden": "Регистрировать медицинские карты может только сотрудник филиала",
            "location": "Для филиала не настроено активное место хранения",
            "duplicate": "Карта с таким номером уже зарегистрирована",
            "conflict": "Номер карты уже зарегистрирован с другими персональными данными",
            "unavailable": "Карта с таким номером уже зарегистрирована и не находится на балансе этого филиала",
            "confirm": "Подтвердите создание отдельной медицинской карты",
        }
        raise CardIntakeError(errors.get(code, "Регистрация отклонена"))

    async def register_from_qr(
        self, *, payload: str, actor_id: uuid.UUID, command_id: uuid.UUID | None = None
    ) -> tuple[Card, bool]:
        """Register a QR card or return an existing available card."""
        data = self.parse_payload(payload)
        protected = await self._protected_registration(data, actor_id, "medical_system_qr", command_id=command_id)
        if protected is not None:
            return protected
        actor, location = await self._actor_and_location(actor_id)
        existing = await self.session.scalar(
            select(Card).where(Card.card_number == data["card_number"]).with_for_update()
        )
        if existing is not None:
            if (
                existing.full_name != data["full_name"]
                or existing.date_of_birth != data["birth_date"]
            ):
                raise CardIntakeError(
                    "Номер карты уже зарегистрирован с другими персональными данными"
                )
            if (
                existing.status != "active"
                or existing.current_location_id != location.id
                or existing.current_shipment_id is not None
                or existing.custody_status != "available"
            ):
                raise CardIntakeError(
                    "Карта с таким номером уже зарегистрирована и не находится на балансе этого филиала"
                )
            return existing, False

        return await self._create_card(data, actor, location, "medical_system_qr"), True

    async def register_manual(
        self, *, actor_id: uuid.UUID, card_number: str, full_name: str,
        birth_date: str, phone: str = "", confirmed: bool = False, command_id: uuid.UUID | None = None,
    ) -> tuple[Card | None, list[Card]]:
        """Check visible name matches before creating a separate medical card."""
        target_ledger = await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)') IS NOT NULL"))
        if target_ledger:
            actor = await self.session.get(User, actor_id)
            if actor is None or not actor.is_active or actor.role != "branch":
                raise CardIntakeError("Регистрировать медицинские карты может только сотрудник филиала")
            location = await self.session.scalar(select(Location).where(Location.kind=="branch",Location.branch_id==actor.branch_id,Location.is_active.is_(True)))
            if location is None:
                raise CardIntakeError("Для филиала не настроено активное место хранения")
        else:
            actor, location = await self._actor_and_location(actor_id)
        card_number, full_name = card_number.strip(), full_name.strip()
        if not card_number or not full_name:
            raise CardIntakeError("Укажите номер карты и ФИО пациента")
        try:
            birthday = date.fromisoformat(birth_date.strip())
        except ValueError as exc:
            raise CardIntakeError("Укажите корректную дату рождения") from exc
        if not target_ledger and await self.session.scalar(select(Card.id).where(Card.card_number == card_number)):
            raise CardIntakeError("Карта с таким номером уже зарегистрирована")
        visible_shipments = select(Shipment.id).where(
            Shipment.status == "in_transit",
            or_(Shipment.from_location_id == location.id, Shipment.to_location_id == location.id),
        )
        candidates = (await self.session.scalars(select(Card).where(
            or_(Card.current_location_id == location.id,
                Card.current_shipment_id.in_(visible_shipments))
        ).order_by(Card.full_name, Card.card_number))).all()
        def normalized(value: str) -> str:
            return " ".join(value.casefold().replace("ё", "е").split())
        matches = [card for card in candidates if normalized(card.full_name) == normalized(full_name)]
        if matches and not confirmed and not target_ledger:
            return None, matches
        data = {"card_number": card_number, "full_name": full_name,
                "birth_date": birthday, "phone": phone.strip() or None}
        try:
            protected = await self._protected_registration(data, actor_id, "manual", confirmed, command_id=command_id)
        except CardIntakeError as exc:
            if target_ledger and not confirmed and str(exc) == "Подтвердите создание отдельной медицинской карты":
                return None, matches
            raise
        if protected is not None:
            return protected[0], []
        return await self._create_card(data, actor, location, "manual"), []

    async def _create_card(self, data: dict, actor: User, location: Location, source: str) -> Card:
        card = Card(
            card_number=data["card_number"],
            full_name=data["full_name"],
            date_of_birth=data["birth_date"],
            phone=data["phone"],
            origin_branch_id=actor.branch_id,
            current_location_id=location.id,
            current_shipment_id=None,
            status="active",
            custody_status="available",
            created_by=actor.id,
        )
        self.session.add(card)
        await self.session.flush()
        self.session.add(DomainEvent(
            event_type=("card.registered_from_medical_system_qr" if source == "medical_system_qr" else "card.registered_manually"),
            aggregate_type="card",
            aggregate_id=card.id,
            actor_user_id=actor.id,
            payload={
                "source": source,
                "location_id": str(location.id),
            },
        ))
        await self.session.flush()
        return card
