"""Ordinary draft lifecycle through protected commands."""
from datetime import date
from uuid import uuid4
import pytest
from sqlalchemy import text
from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow, ShipmentWorkflowError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations

@pytest.mark.asyncio
async def test_protected_draft_lifecycle(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_draft(uuid,text,uuid,uuid,uuid,uuid,uuid[])') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, loc, archive, _, actor, _, co, courier = await seed_locations(pg_session)
    card=Card(card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=loc.id,status="active")
    pg_session.add(card)
    await pg_session.flush()
    uid,other,src,dst,cr=actor.id,co.id,loc.id,archive.id,courier.id
    service=PostgreSQLShipmentWorkflow(pg_session)
    box=await service.create_box(location_id=src,actor_id=uid,card_ids=[card.id])
    bid=box.id
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.shipments,public.shipment_boxes,public.domain_events TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.shipments,public.shipment_boxes,public.domain_events FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.shipments','INSERT')"))
        draft=await service.create_draft(from_location_id=src,to_location_id=dst,courier_id=cr,issued_by=uid)
        sid=draft.id
        with pytest.raises(ShipmentWorkflowError):
            await service.add_box(shipment_id=sid,box_id=bid,actor_id=other)
        await service.add_box(shipment_id=sid,box_id=bid,actor_id=uid)
        await service.edit_box_draft(shipment_id=sid,actor_id=uid,box_ids=[bid],courier_id=cr)
        assert await pg_session.scalar(text("SELECT count(*) FROM public.shipment_boxes WHERE shipment_id=:id"),{"id":sid})==1
        result=await service.cancel_draft(shipment_id=sid,actor_id=uid)
        assert result.status=="cancelled"
        with pytest.raises(ShipmentWorkflowError):
            await service.add_box(shipment_id=sid,box_id=bid,actor_id=uid)
        await pg_session.execute(text("RESET ROLE"))
