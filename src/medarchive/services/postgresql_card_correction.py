"""I08 explicit correction of patient name and date of birth."""
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    Card, DomainEvent, Location, Shipment, User, UserPermission,
)


class CardCorrectionError(ValueError):
    pass


class PostgreSQLCardCorrection:
    ROLES = ("branch", "central_office", "archive", "admin")

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _authorized_card(self, actor_id: UUID, card_id: UUID, *, lock: bool = True):
        actor_query = select(User).where(
            User.id == actor_id, User.is_active.is_(True),
            User.role.in_(self.ROLES),
        )
        actor = await self.session.scalar((actor_query.with_for_update() if lock else actor_query).execution_options(populate_existing=True))
        if actor is None:
            raise CardCorrectionError("Недостаточно прав")
        grant_query = select(UserPermission.user_id).where(
            UserPermission.user_id == actor.id,
            UserPermission.permission_code == "card_correct",
        )
        grant = await self.session.scalar(grant_query.with_for_update() if lock else grant_query)
        if grant is None:
            raise CardCorrectionError("Нет полномочия на исправление данных карты")
        statement = select(Card).where(Card.id == card_id)
        if actor.role != "admin":
            locations = select(Location.id).where(
                Location.kind == actor.role, Location.is_active.is_(True))
            if actor.role == "branch":
                if actor.branch_id is None:
                    raise CardCorrectionError("Недостаточно прав")
                locations = locations.where(Location.branch_id == actor.branch_id)
            shipments = select(Shipment.id).where(
                Shipment.status.in_(("in_transit", "partially_received")),
                or_(Shipment.from_location_id.in_(locations),
                    Shipment.to_location_id.in_(locations)),
            )
            statement = statement.where(or_(
                Card.current_location_id.in_(locations),
                Card.current_shipment_id.in_(shipments),
            ))
        card = await self.session.scalar((statement.with_for_update() if lock else statement).execution_options(
            populate_existing=True))
        if card is None:
            raise CardCorrectionError("Карта недоступна")
        return actor, card

    async def inspect(self, *, actor_id: UUID, card_id: UUID) -> Card:
        _, card = await self._authorized_card(actor_id, card_id, lock=False)
        return card

    async def correct(self, *, actor_id: UUID, card_id: UUID, full_name: str,
                      birth_date: str, reason: str, command_id: UUID | None = None):
        name, reason = " ".join(full_name.split()), reason.strip()
        if not name or not reason:
            raise CardCorrectionError("Укажите ФИО и причину исправления")
        try:
            birthday = date.fromisoformat(birth_date)
        except ValueError as exc:
            raise CardCorrectionError("Укажите корректную дату рождения") from exc
        if await self.session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_correct_card(uuid,uuid,text,date,text)') IS NOT NULL"
        )):
            params = {"actor":actor_id,"card":card_id,"name":name,"birth":birthday,"reason":reason}
            if await self.session.scalar(text("SELECT to_regprocedure('public.medarchive_correct_card_command(uuid,uuid,text,date,text,uuid,uuid)') IS NOT NULL")):
                key = command_id or uuid4()
                envelope = await self.session.scalar(text("SELECT public.medarchive_correct_card_command(:actor,:card,:name,:birth,:reason,:key,:key)"),{**params,"key":key})
                result = "ok" if envelope["result_code"] == "success" else envelope["result_code"]
            else:
                result = await self.session.scalar(text("SELECT public.medarchive_correct_card(:actor,:card,:name,:birth,:reason)"),params)
            if result == "ok":
                loaded = self.session.identity_map.get(self.session.identity_key(Card, card_id))
                if loaded is not None:
                    await self.session.refresh(loaded)
                return
            errors = {
                "conflict": "Карта с такими данными уже зарегистрирована",
                "invalid": "Укажите ФИО и причину исправления",
                "forbidden": "Недостаточно прав",
                "no_grant": "Нет полномочия на исправление данных карты",
                "unavailable": "Карта недоступна",
                "unchanged": "Данные карты не изменились",
            }
            raise CardCorrectionError(errors.get(result, "Исправление отклонено"))
        if await self.session.scalar(text(
            "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
        )):
            raise RuntimeError("I10 card correction migration is required")
        async with self.session.begin_nested():
            actor, card = await self._authorized_card(actor_id, card_id)
            before = {"full_name": card.full_name,
                      "date_of_birth": card.date_of_birth.isoformat()}
            after = {"full_name": name, "date_of_birth": birthday.isoformat()}
            if before == after:
                raise CardCorrectionError("Данные карты не изменились")
            card.full_name = name
            card.date_of_birth = birthday
            self.session.add(DomainEvent(
                event_type="card.corrected", aggregate_type="card",
                aggregate_id=card.id, actor_user_id=actor.id,
                payload={"before": before, "after": after,
                         "reason": reason, "actor_name": actor.full_name},
            ))
            await self.session.flush()
