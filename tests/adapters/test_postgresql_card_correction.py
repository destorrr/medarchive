"""I08 correction permission, scope and immutable history."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from medarchive.adapters.postgresql.models import Card, DomainEvent, User
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_correction import CardCorrectionError, PostgreSQLCardCorrection
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_card_correction_requires_grant_and_scope(pg_session):
    branch, _, _, central, branch_user, _, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Admin",
                 role="admin", is_active=True)
    card = Card(card_number=uuid4().hex, full_name="Original patient",
                date_of_birth=date(1980, 1, 1), phone="123",
                origin_branch_id=branch.id, current_location_id=central.id, status="active")
    pg_session.add_all([admin, card])
    await pg_session.flush()
    card_id, co_id, branch_id, admin_id = card.id, requester.id, branch_user.id, admin.id
    number = card.card_number
    service = PostgreSQLCardCorrection(pg_session)
    args = dict(card_id=card_id, full_name="Corrected patient",
                birth_date="1981-02-03", reason="Исправление ошибки")
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=co_id, **args)
    permissions = PostgreSQLAdminService(pg_session)
    await permissions.set_card_correct(branch_id, enabled=True, actor_id=admin_id)
    await permissions.set_card_correct(co_id, enabled=True, actor_id=admin_id)
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=branch_id, **args)
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=admin_id, **args)
    await service.correct(actor_id=co_id, **args)
    await pg_session.refresh(card)
    assert card.full_name == "Corrected patient"
    assert card.date_of_birth == date(1981, 2, 3)
    assert card.card_number == number and card.phone == "123"
    assert card.current_location_id == central.id and card.status == "active"
    event = await pg_session.scalar(select(DomainEvent).where(
        DomainEvent.aggregate_id == card_id, DomainEvent.event_type == "card.corrected"))
    assert event.actor_user_id == co_id
    assert event.payload["before"]["full_name"] == "Original patient"
    assert event.payload["after"]["date_of_birth"] == "1981-02-03"
    assert event.payload["reason"] == args["reason"]
    await permissions.set_card_correct(co_id, enabled=False, actor_id=admin_id)
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=co_id, **args)
