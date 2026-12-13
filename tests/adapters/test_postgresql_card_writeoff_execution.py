"""Writeoff execution against the committed I08 schema."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card, User
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_writeoff import (
    CardWriteoffError, PostgreSQLCardWriteoffRequests,
)
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_writeoff_execution_requires_grant_and_preserves_card(pg_session):
    # Foundation runs historical regressions on 0024i and this test again
    # against the independent clean database upgraded to active head.
    revision = await pg_session.scalar(text("SELECT version_num FROM alembic_version"))
    if revision == "0024i_archive_repack":
        pytest.skip("Execution requires committed I08 schema; run in target CI step")
    branch, _, _, central, _, archivist, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Admin",
                 role="admin", is_active=True)
    card = Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic patient",
                date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                current_location_id=central.id, status="active")
    pg_session.add_all([admin, card])
    await pg_session.flush()
    card_id, co_id, archive_id, admin_id = card.id, requester.id, archivist.id, admin.id
    workflow = PostgreSQLCardWriteoffRequests(pg_session)
    first = await workflow.submit(actor_id=co_id, card_id=card_id, reason_code="lost")
    await workflow.start_processing(request_id=first, actor_id=archive_id)
    await workflow.reject(request_id=first, actor_id=archive_id, reason_code="basis_not_confirmed")
    with pytest.raises(CardWriteoffError,match="устранение"):
        await workflow.submit(actor_id=co_id, card_id=card_id, reason_code="damaged")
    second = await workflow.submit(actor_id=co_id, card_id=card_id, reason_code="damaged", rejection_resolved=True)
    assert await pg_session.scalar(text("SELECT payload->>\'previous_rejected_request_id\' FROM public.domain_events WHERE aggregate_id=:id AND event_type=\'card_writeoff_request.submitted\'"),{"id":second}) == str(first)
    await workflow.start_processing(request_id=second, actor_id=archive_id)
    with pytest.raises(CardWriteoffError):
        await workflow.execute(request_id=second, actor_id=archive_id)
    permissions = PostgreSQLAdminService(pg_session)
    with pytest.raises(ValueError):
        await permissions.set_permission(co_id, code="card_writeoff_execute", enabled=True, actor_id=admin_id)
    await permissions.set_permission(archive_id, code="card_writeoff_execute", enabled=True, actor_id=admin_id)
    await workflow.execute(request_id=second, actor_id=archive_id)
    with pytest.raises(CardWriteoffError):
        await workflow.execute(request_id=second, actor_id=archive_id)
    await pg_session.refresh(card)
    assert card.status == "written_off"
    assert card.current_location_id == central.id and card.current_shipment_id is None
    assert card.custody_status == "available"
    assert await pg_session.scalar(text("SELECT status FROM card_writeoff_requests WHERE id=:id"), {"id": first}) == "rejected"
    assert await pg_session.scalar(text("SELECT status FROM card_writeoff_requests WHERE id=:id"), {"id": second}) == "completed"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM domain_events WHERE aggregate_id=:card AND event_type='card.written_off'
    """), {"card": card_id}) == 1

    with pytest.raises(CardWriteoffError):
        await workflow.restore(card_id=card_id, actor_id=archive_id, reason="Ошибка")
    with pytest.raises(CardWriteoffError):
        await workflow.restore(card_id=card_id, actor_id=admin_id, reason=" ")
    await workflow.restore(card_id=card_id, actor_id=admin_id, reason="Ошибочное списание")
    await pg_session.refresh(card)
    assert card.status == "active"
    assert card.current_location_id == central.id and card.current_shipment_id is None
    assert card.custody_status == "available"
    assert await pg_session.scalar(text("SELECT status FROM card_writeoff_requests WHERE id=:id"), {"id": second}) == "completed"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM domain_events e JOIN domain_events original
          ON original.id=e.correction_of_event_id
        WHERE e.aggregate_id=:card AND e.event_type='card.restored'
          AND original.event_type='card.written_off'
    """), {"card": card_id}) == 1
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM admin_security_audit
        WHERE aggregate_id=:card AND event_type='admin.card_restored'
    """), {"card": card_id}) == 1
    with pytest.raises(CardWriteoffError):
        await workflow.restore(card_id=card_id, actor_id=admin_id, reason="Повтор")


@pytest.mark.asyncio
async def test_writeoff_blocks_packing_and_grouped_reservation(pg_session):
    from medarchive.services.postgresql_shipment_workflow import (
        PostgreSQLShipmentWorkflow, ShipmentWorkflowError,
    )
    from medarchive.services.postgresql_grouped_requests import (
        PostgreSQLGroupedRequests, GroupedRequestError,
    )
    if await pg_session.scalar(text("SELECT version_num FROM alembic_version")) == "0024i_archive_repack":
        pytest.skip("Target integration runs in active schema CI step")
    branch, _, archive, central, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=loc.id, status="active") for loc in (central, archive)]
    pg_session.add_all(cards)
    await pg_session.flush()
    co_card, archive_card = [card.id for card in cards]
    co_id, central_id = requester.id, central.id
    workflow = PostgreSQLCardWriteoffRequests(pg_session)
    first = await workflow.submit(actor_id=co_id, card_id=co_card, reason_code="lost")
    second = await workflow.submit(actor_id=co_id, card_id=archive_card, reason_code="lost")
    shipping = PostgreSQLShipmentWorkflow(pg_session)
    with pytest.raises(ShipmentWorkflowError):
        async with pg_session.begin_nested():
            await shipping.create_box(location_id=central_id, actor_id=co_id, card_ids=[co_card])
    grouped = PostgreSQLGroupedRequests(pg_session)
    with pytest.raises(GroupedRequestError):
        await grouped.create_draft(actor_id=co_id, card_ids=[archive_card])
    await workflow.cancel(request_id=first, actor_id=co_id, role="central_office", reason="Ошибка")
    await workflow.cancel(request_id=second, actor_id=co_id, role="central_office", reason="Ошибка")
    await shipping.create_box(location_id=central_id, actor_id=co_id, card_ids=[co_card])
    await grouped.create_draft(actor_id=co_id, card_ids=[archive_card])


@pytest.mark.asyncio
async def test_protected_writeoff_runtime(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_writeoff(uuid,text,uuid,uuid,text,text,text)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, _, central, _, archivist, requester, _ = await seed_locations(pg_session)
    admin=User(username=uuid4().hex,password_hash="x",full_name="Admin",role="admin",is_active=True)
    card=Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=central.id,status="active")
    pg_session.add_all([admin,card])
    await pg_session.flush()
    cid,uid,rid,aid=card.id,archivist.id,requester.id,admin.id
    await PostgreSQLAdminService(pg_session).set_permission(uid,code="card_writeoff_execute",enabled=True,actor_id=aid)
    service=PostgreSQLCardWriteoffRequests(pg_session)
    tables="public.cards,public.card_writeoff_requests,public.domain_events,public.admin_security_audit"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        first=await service.submit(actor_id=rid,card_id=cid,reason_code="lost")
        await service.cancel(request_id=first,actor_id=rid,role="central_office",reason="Test")
        second=await service.submit(actor_id=rid,card_id=cid,reason_code="damaged")
        await service.start_processing(request_id=second,actor_id=uid)
        await service.reject(request_id=second,actor_id=uid,reason_code="basis_not_confirmed")
        with pytest.raises(CardWriteoffError):
            await service.submit(actor_id=rid,card_id=cid,reason_code="damaged")
        third=await service.submit(actor_id=rid,card_id=cid,reason_code="damaged",rejection_resolved=True)
        await service.start_processing(request_id=third,actor_id=uid)
        await service.execute(request_id=third,actor_id=uid)
        assert await pg_session.scalar(text("SELECT status FROM public.cards WHERE id=:id"),{"id":cid})=="written_off"
        await service.restore(card_id=cid,actor_id=aid,reason="Test")
        assert await pg_session.scalar(text("SELECT status FROM public.cards WHERE id=:id"),{"id":cid})=="active"
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
