"""Protected grouped P09 commands on the committed target schema."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_grouped_requests import GroupedRequestError, PostgreSQLGroupedRequests
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_protected_grouped_draft(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_draft(uuid,text,uuid,uuid[])') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980,1,1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids=[c.id for c in cards]
    uid,other=requester.id,archivist.id
    service=PostgreSQLGroupedRequests(pg_session)
    tables="public.archive_requests,public.archive_request_items,public.domain_events"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.archive_requests','INSERT')"))
        with pytest.raises(GroupedRequestError):
            await service.create_draft(actor_id=other,card_ids=ids)
        parent=await service.create_draft(actor_id=uid,card_ids=ids)
        with pytest.raises(GroupedRequestError):
            await service.create_draft(actor_id=uid,card_ids=ids)
        await service.edit_draft(request_id=parent,actor_id=uid,card_ids=ids[:1])
        await service.edit_draft(request_id=parent,actor_id=uid,card_ids=ids)
        await service.submit(request_id=parent,actor_id=uid)
        assert await pg_session.scalar(text("SELECT status FROM public.archive_requests WHERE id=:id"),{"id":parent})=="submitted"
        assert await pg_session.scalar(text("SELECT count(*) FROM public.archive_request_items WHERE request_id=:id AND reservation_active"),{"id":parent})==2
        with pytest.raises(GroupedRequestError):
            await service.edit_draft(request_id=parent,actor_id=uid,card_ids=ids[:1])
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
