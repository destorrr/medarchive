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
    card=Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=loc.id,status="active")
    pg_session.add(card)
    await pg_session.flush()
    uid,other,src,dst,cr=actor.id,co.id,loc.id,archive.id,courier.id
    service=PostgreSQLShipmentWorkflow(pg_session)
    box=await service.create_box(service_year=2024, location_id=src,actor_id=uid,card_ids=[card.id])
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


@pytest.mark.asyncio
async def test_protected_ordinary_transport(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_transport(uuid,text,uuid,uuid)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, loc, archive, _, actor, receiver, _, courier = await seed_locations(pg_session)
    service=PostgreSQLShipmentWorkflow(pg_session)
    uid,rid,src,dst,cr=actor.id,receiver.id,loc.id,archive.id,courier.id
    bids=[]
    for _ in range(2):
        card=Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
                  origin_branch_id=branch.id,current_location_id=src,status="active")
        pg_session.add(card)
        await pg_session.flush()
        box=await service.create_box(service_year=2024, location_id=src,actor_id=uid,card_ids=[card.id])
        bids.append(box.id)
    draft=await service.create_draft(from_location_id=src,to_location_id=dst,courier_id=cr,issued_by=uid)
    sid=draft.id
    for bid in bids:
        await service.add_box(shipment_id=sid,box_id=bid,actor_id=uid)
    tables="public.shipments,public.shipment_boxes,public.boxes,public.cards,public.domain_events"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(ShipmentWorkflowError):
            await service.hand_over(shipment_id=sid,actor_id=rid)
        key=uuid4()
        result=await service.hand_over(shipment_id=sid,actor_id=uid,command_id=key)
        if await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_transport_command(uuid,text,uuid,uuid,uuid,uuid)') IS NOT NULL")):
            await service.hand_over(shipment_id=sid,actor_id=uid,command_id=key)
            assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:sid AND event_type='shipment.handed_over'"),{"sid":sid})==1
        assert result.status=="in_transit"
        with pytest.raises(ShipmentWorkflowError):
            await service.receive_box(actual_count=1,shipment_id=sid,box_id=bids[0],actor_id=uid)
        count_key=uuid4()
        await service.receive_box(actual_count=1,shipment_id=sid,box_id=bids[0],actor_id=rid,command_id=count_key)
        await pg_session.refresh(result)
        assert result.status=="in_transit"
        await service.receive_box(actual_count=1,shipment_id=sid,box_id=bids[0],actor_id=rid,command_id=count_key)
        await service.receive_box(actual_count=1,shipment_id=sid,box_id=bids[1],actor_id=rid)
        await pg_session.refresh(result)
        assert result.status=="received"
        assert await pg_session.scalar(text("SELECT count(*) FROM public.shipment_boxes WHERE shipment_id=:sid AND received_at IS NOT NULL"),{"sid":sid})==2
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:sid AND event_type='shipment.box_received'"),{"sid":sid})==2
        await pg_session.execute(text("RESET ROLE"))


@pytest.mark.asyncio
async def test_protected_shipment_discrepancy(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, loc, archive, _, actor, receiver, _, courier = await seed_locations(pg_session)
    service=PostgreSQLShipmentWorkflow(pg_session)
    uid,rid,src,dst,cr=actor.id,receiver.id,loc.id,archive.id,courier.id
    card=Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=src,status="active")
    pg_session.add(card)
    await pg_session.flush()
    box=await service.create_box(service_year=2024, location_id=src,actor_id=uid,card_ids=[card.id])
    bid=box.id
    draft=await service.create_draft(from_location_id=src,to_location_id=dst,courier_id=cr,issued_by=uid)
    sid=draft.id
    await service.add_box(shipment_id=sid,box_id=bid,actor_id=uid)
    await service.hand_over(shipment_id=sid,actor_id=uid)
    tables="public.shipments,public.shipment_boxes,public.boxes,public.cards,public.domain_events,public.shipment_discrepancies"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(ShipmentWorkflowError):
            await service.record_box_discrepancy(shipment_id=sid,box_id=bid,kind="missing_box",actor_id=uid)
        await service.record_box_discrepancy(shipment_id=sid,box_id=bid,kind="missing_box",actor_id=rid)
        did=await pg_session.scalar(text("SELECT id FROM public.shipment_discrepancies WHERE shipment_id=:sid"),{"sid":sid})
        with pytest.raises(ShipmentWorkflowError):
            await service.receive_box(actual_count=1,shipment_id=sid,box_id=bid,actor_id=rid)
        result=await service.resolve_box_discrepancy(shipment_id=sid,discrepancy_id=did,actor_id=rid)
        assert result.status=="in_transit"
        await service.receive_box(actual_count=1,shipment_id=sid,box_id=bid,actor_id=rid)
        await pg_session.refresh(result)
        assert result.status=="received"
        eid=await pg_session.scalar(text("SELECT id FROM public.domain_events WHERE aggregate_id=:sid AND event_type='shipment.box_received'"),{"sid":sid})
        await service.correct_box_receipt(shipment_id=sid,box_id=bid,original_event_id=eid,reason_code="wrong_box",actor_id=rid)
        await pg_session.refresh(result)
        assert result.status == 'in_transit'
        assert result.received_at is None and result.received_by is None
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:sid AND event_type='shipment.reopened'"),{"sid":sid}) == 1
        await service.receive_box(actual_count=1,shipment_id=sid,box_id=bid,actor_id=rid)
        await pg_session.refresh(result)
        assert result.status == 'received'
        assert result.received_at is not None and result.received_by == rid
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:sid AND event_type='shipment.box_received'"),{"sid":sid})==2
        await pg_session.execute(text("RESET ROLE"))


@pytest.mark.asyncio
async def test_protected_courier_batch_rolls_back_and_replays(pg_session):
    from sqlalchemy import func, select
    from medarchive.adapters.postgresql.models import Courier, DomainEvent, Shipment, ShipmentBox

    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_shipment_draft_command(uuid,text,uuid,uuid,uuid,uuid,uuid[],uuid,uuid)') IS NOT NULL")):
        pytest.skip("Protected shipment ledger required")
    branch, loc, archive, _, actor, _, _, courier = await seed_locations(pg_session)
    another = Courier(full_name=f"Batch courier {uuid4().hex}", is_active=True)
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic patient", date_of_birth=date(1980, 1, 1),
                  origin_branch_id=branch.id, current_location_id=loc.id, status="active") for _ in range(3)]
    pg_session.add_all([another, *cards])
    await pg_session.flush()
    service = PostgreSQLShipmentWorkflow(pg_session)
    boxes = [await service.create_box(service_year=2024, location_id=loc.id, actor_id=actor.id, card_ids=[card.id]) for card in cards]
    empty = await service.create_box(service_year=2024, location_id=loc.id, actor_id=actor.id)
    first, second = sorted([courier.id, another.id])
    key = uuid4()
    args = dict(from_location_id=loc.id, to_location_id=archive.id, actor_id=actor.id, command_id=key)
    manifest = [(boxes[0].id, first), (boxes[1].id, second)]
    before = await pg_session.scalar(text("SELECT count(*) FROM command_ledger"))
    await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
    with pytest.raises(ShipmentWorkflowError, match="пустую коробку"):
        await service.create_box_drafts(**args, assignments=[manifest[0], (empty.id, second)])
    assert await pg_session.scalar(select(func.count()).select_from(Shipment).where(
        Shipment.issued_by == actor.id)) == 0
    assert await pg_session.scalar(select(func.count()).select_from(ShipmentBox).where(
        ShipmentBox.box_id.in_([pair[0] for pair in manifest] + [empty.id]))) == 0
    assert await pg_session.scalar(select(func.count()).select_from(DomainEvent).where(
        DomainEvent.actor_user_id == actor.id, DomainEvent.aggregate_type == "shipment")) == 0
    await pg_session.execute(text("RESET ROLE"))
    assert await pg_session.scalar(text("SELECT count(*) FROM command_ledger")) == before

    await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
    with pytest.raises(ShipmentWorkflowError, match="только одного курьера"):
        await service.create_box_drafts(**args, assignments=[manifest[0], (manifest[0][0], second)])
    drafts = await service.create_box_drafts(**args, assignments=manifest)
    assert [draft.courier_id for draft in drafts] == [first, second]
    draft_ids = [draft.id for draft in drafts]
    replayed = await service.create_box_drafts(**args, assignments=list(reversed(manifest)))
    assert [draft.id for draft in replayed] == draft_ids
    with pytest.raises(ShipmentWorkflowError, match="другим составом"):
        await service.create_box_drafts(**args, assignments=[manifest[0], (boxes[2].id, second)])
    assert await pg_session.scalar(select(func.count()).select_from(Shipment).where(
        Shipment.issued_by == actor.id)) == 2
    assert (await service.hand_over(shipment_id=draft_ids[0], actor_id=actor.id)).status == "in_transit"
    assert await pg_session.scalar(select(Shipment.status).where(Shipment.id == draft_ids[1])) == "draft"
    assert (await service.hand_over(shipment_id=draft_ids[1], actor_id=actor.id)).status == "in_transit"
    await pg_session.execute(text("RESET ROLE"))
