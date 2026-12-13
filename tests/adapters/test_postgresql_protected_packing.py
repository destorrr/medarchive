"""Target packing commands with restricted runtime."""
from datetime import date
from uuid import uuid4
import pytest
from sqlalchemy import text
from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow, ShipmentWorkflowError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations

@pytest.mark.asyncio
async def test_protected_packing(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean,integer,uuid)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, loc, _, _, actor, _, co, _ = await seed_locations(pg_session)
    card=Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=loc.id,status="active")
    pg_session.add(card)
    await pg_session.flush()
    cid,uid,other,lid=card.id,actor.id,co.id,loc.id
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.boxes,public.box_cycles,public.box_card_memberships,public.domain_events TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.boxes,public.box_cycles,public.box_card_memberships,public.domain_events FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        service=PostgreSQLShipmentWorkflow(pg_session)
        with pytest.raises(ShipmentWorkflowError):
            await service.create_box(location_id=lid,actor_id=other,card_ids=[cid])
        key=uuid4()
        box=await service.create_box(location_id=lid,actor_id=uid,card_ids=[cid],command_id=key)
        if await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid,integer)') IS NOT NULL")):
            replay=await service.create_box(location_id=lid,actor_id=uid,card_ids=[cid],command_id=key)
            assert replay.id == box.id
            with pytest.raises(ShipmentWorkflowError):
                await service.create_box(location_id=lid,actor_id=uid,card_ids=[],command_id=key)
        if await pg_session.scalar(text("SELECT to_regclass('public.medarchive_box_number_seq') IS NOT NULL")):
            assert box.box_number.startswith('BX-') and box.box_number[3:].isdigit()
            second = await service.create_box(location_id=lid,actor_id=uid)
            assert second.box_number.startswith('BX-') and second.box_number[3:].isdigit()
            assert int(second.box_number[3:]) > int(box.box_number[3:])
        bid=box.id
        with pytest.raises(ShipmentWorkflowError):
            await service.add_card_to_box(box_id=bid,card_id=cid,actor_id=uid)
        await service.remove_card_from_box(box_id=bid,card_id=cid,actor_id=uid)
        await service.add_card_to_box(box_id=bid,card_id=cid,actor_id=uid)
        assert await pg_session.scalar(text("SELECT count(*) FROM public.box_cycles WHERE box_id=:id"),{"id":bid})==0
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:id AND event_type='card.added_to_box'"),{"id":cid})==2
        await pg_session.execute(text("RESET ROLE"))


@pytest.mark.asyncio
async def test_protected_box_writeoff_ledger(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_box_writeoff(uuid,uuid,uuid,uuid)') IS NOT NULL")):
        pytest.skip("Target ledger migration required")
    _, loc, _, _, actor, _, co, _ = await seed_locations(pg_session)
    uid,oid,lid = actor.id,co.id,loc.id
    service = PostgreSQLShipmentWorkflow(pg_session)
    box = await service.create_box(location_id=lid,actor_id=uid)
    bid = box.id
    command, correlation = uuid4(), uuid4()
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.boxes,public.domain_events TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.boxes,public.domain_events FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(ShipmentWorkflowError):
            await service.write_off_box(box_id=bid,actor_id=oid)
        result = await service.write_off_box(box_id=bid,actor_id=uid,command_id=command,correlation_id=correlation)
        assert result.status == "written_off"
        replay = await service.write_off_box(box_id=bid,actor_id=uid,command_id=command,correlation_id=correlation)
        assert replay.id == bid
        with pytest.raises(ShipmentWorkflowError):
            await service.write_off_box(box_id=bid,actor_id=oid,command_id=command)
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:b AND event_type='box.written_off'"),{"b":bid}) == 1
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.command_ledger','INSERT')"))
        await pg_session.execute(text("RESET ROLE"))
    assert await pg_session.scalar(text("SELECT count(*) FROM public.command_ledger WHERE command_id=:c"),{"c":command}) == 1
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
