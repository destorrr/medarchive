"""Validate QR payloads and register cards received from the medical system."""

from __future__ import annotations

import json
import uuid
from datetime import date

from sqlalchemy import select, or_, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Card, Location, Shipment, User


class CardIntakeError(ValueError):
    """A QR payload or card-intake transition is invalid."""


class QRFormatError(CardIntakeError):
    """Malformed encoding or top-level structure, without the scanned content."""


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
            raise QRFormatError("QR-код не содержит корректный JSON") from exc
        if not isinstance(data, dict):
            raise QRFormatError("Ожидается JSON-объект медицинской карты")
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

    async def _register(self, *, actor_id, box_id, data, source, confirmed, command_id):
        if not box_id:
            raise CardIntakeError("Сначала выберите первоначальную коробку")
        result = await self.session.scalar(text("""
            SELECT public.medarchive_register_card_command(:actor,:box,:card_number,:full_name,
                :birth_date,:phone,:source,:confirmed,:key,:key)
        """), {**data, "actor": actor_id, "box": box_id, "source": source, "confirmed": confirmed,
               "key": command_id or uuid.uuid4()})
        code = result["result_code"]
        if code == "confirm":
            return None, code
        if code != "success":
            message = {
                "year": "Недопустимый год первоначальной коробки. Регистрация невозможна.",
                "box": "Нужна первоначальная коробка вашего филиала",
                "box_manifest": "Коробка уже включена в отправление",
                "unavailable": "Эта карта недоступна для добавления",
                "reserved": "Карта зарезервирована",
                "membership": "Карта уже находится в другой коробке",
                "conflict": "Карта с такими данными уже зарегистрирована. Повторите поиск.",
                "writeoff": "Есть незавершённый запрос на списание",
            }.get(code, "Регистрация отклонена")
            place = result["result_payload"].get("location")
            if place:
                message += ". Местонахождение: " + place
            raise CardIntakeError(message)
        payload = result["result_payload"]
        card = await self.session.get(Card, uuid.UUID(payload["card_id"]), populate_existing=True)
        return card, payload["registration_code"]

    async def register_from_qr(self, *, payload, actor_id, box_id, command_id=None):
        card, code = await self._register(data=self.parse_payload(payload), actor_id=actor_id,
                                          box_id=box_id, source="medical_system_qr",
                                          confirmed=False, command_id=command_id)
        self.registration_code = code
        return card, code == "created"

    async def register_manual(self, *, actor_id, box_id, card_number, full_name, birth_date,
                              phone="", confirmed=False, command_id=None):
        try:
            birthday = date.fromisoformat(birth_date.strip())
        except ValueError as exc:
            raise CardIntakeError("Укажите корректную дату рождения") from exc
        data = dict(card_number=card_number.strip(), full_name=full_name.strip(),
                    birth_date=birthday, phone=phone.strip() or None)
        card, code = await self._register(data=data, actor_id=actor_id, box_id=box_id,
                                          source="manual", confirmed=confirmed, command_id=command_id)
        if code != "confirm":
            return card, []
        # Suggestions only. The command uses exact equality for the physical key.
        actor = await self.session.get(User, actor_id)
        location = select(Location.id).where(Location.kind == "branch",
            Location.branch_id == actor.branch_id, Location.is_active.is_(True)).scalar_subquery()
        transit = select(Shipment.id).where(Shipment.status == "in_transit",
            or_(Shipment.from_location_id == location, Shipment.to_location_id == location))
        visible = await self.session.scalars(select(Card).where(
            Card.origin_branch_id == actor.branch_id,
            or_(Card.current_location_id == location, Card.current_shipment_id.in_(transit))
        ).order_by(Card.full_name, Card.card_number, Card.id))

        def normalized(value):
            return " ".join(value.casefold().replace("ё", "е").split())

        return None, [c for c in visible if normalized(c.full_name) == normalized(data["full_name"])]
