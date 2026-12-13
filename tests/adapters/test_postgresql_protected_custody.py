"""Protected external custody on the committed target schema."""
from datetime import date
from uuid import uuid4
import pytest
from sqlalchemy import text
from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_card_custody import PostgreSQLCardCustodyWorkflow, CardCustodyWorkflowError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations

@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["at_court","at_insurance","at_external_organization"])
async def test_protected_custody_round_trip(pg_session,state):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_external_custody(uuid,uuid,text,text,text)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, _, central, branch_user, _, co, _ = await seed_locations(pg_session)
    card = Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
                origin_branch_id=branch.id,current_location_id=central.id,status="active")
    pg_session.add(card)
    await pg_session.flush()
    cid,uid,bid,loc = card.id,co.id,branch_user.id,central.id
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.cards, public.domain_events TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.cards,public.domain_events FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.cards','UPDATE')"))
        service = PostgreSQLCardCustodyWorkflow(pg_session)
        with pytest.raises(CardCustodyWorkflowError):
            await service.mark_external(card_id=cid,actor_id=bid,custody_status=state,organization="Synthetic organization")
        marked = await service.mark_external(card_id=cid,actor_id=uid,custody_status=state,organization="Synthetic organization",comment="start")
        assert marked.custody_status == state and marked.current_location_id == loc
        with pytest.raises(CardCustodyWorkflowError):
            await service.mark_external(card_id=cid,actor_id=uid,custody_status=state,organization="Duplicate")
        returned = await service.return_to_central_office(card_id=cid,actor_id=uid,comment="return")
        assert returned.custody_status == "available" and returned.current_location_id == loc
        assert returned.external_since is None and returned.external_organization is None
        with pytest.raises(CardCustodyWorkflowError):
            await service.return_to_central_office(card_id=cid,actor_id=uid)
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:id AND event_type IN ('card.external_custody_started','card.external_custody_returned')"),{"id":cid}) == 2
        await pg_session.execute(text("RESET ROLE"))
