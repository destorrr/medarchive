"""Protected grouped P09 commands on the committed target schema."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_grouped_requests import GroupedRequestError, PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow, ShipmentWorkflowError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_protected_grouped_draft(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_draft(uuid,text,uuid,uuid[])') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic patient",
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


@pytest.mark.asyncio
async def test_protected_grouped_processing(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text)') IS NOT NULL")):
        pytest.skip("Target schema required")
    from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards=[Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
                origin_branch_id=branch.id,current_location_id=archive.id,status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids=[c.id for c in cards]
    uid,rid=archivist.id,requester.id
    box=await PostgreSQLShipmentWorkflow(pg_session).create_box(location_id=archive.id,actor_id=uid,card_ids=ids)
    bid=box.id
    service=PostgreSQLGroupedRequests(pg_session)
    parent=await service.create_draft(actor_id=rid,card_ids=ids)
    await service.submit(request_id=parent,actor_id=rid)
    tables="public.archive_requests,public.archive_request_items,public.boxes,public.box_cycles,public.box_card_memberships,public.box_placements,public.domain_events"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await pg_session.scalar(text("SELECT has_function_privilege(current_user,'public.medarchive_grouped_pack(uuid,uuid,uuid,uuid[],text,boolean,uuid)','EXECUTE')"))
        with pytest.raises(GroupedRequestError):
            await service.start_processing(request_id=parent,actor_id=rid)
        key=uuid4()
        await service.start_processing(request_id=parent,actor_id=uid,command_id=key)
        if await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid)') IS NOT NULL")):
            await service.start_processing(request_id=parent,actor_id=uid,command_id=key)
            assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:id AND event_type='archive_request.processing_started'"),{"id":parent})==1
        items=list((await pg_session.scalars(text("SELECT id FROM public.archive_request_items WHERE request_id=:id ORDER BY card_id"),{"id":parent})).all())
        assert not await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.box_cycles WHERE box_id=:box AND ended_at IS NULL)"),{"box":bid})
        args={"request_id":parent,"actor_id":uid}
        assert await pg_session.scalar(text("SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL"), {"b":bid}) == 2
        await service.confirm_found(**args, item_ids=[items[0]])
        await service.remove_item(**args,item_id=items[0],target_box_id=bid,comment="Test")
        await service.restore_item(**args,item_id=items[0],source_box_id=bid)
        await service.mark_not_found(**args,item_id=items[0])
        assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:r"), {"r":parent}) == "processing"
        with pytest.raises(GroupedRequestError):
            await service.complete_empty(request_id=parent,actor_id=rid)
        with pytest.raises(GroupedRequestError):
            await service.complete_empty(**args)
        final_key = uuid4()
        for _ in range(2):
            await service.mark_not_found(**args,item_id=items[1],command_id=final_key)
        assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:r"), {"r":parent}) == "completed"
        assert await pg_session.scalar(text("SELECT count(*) FROM archive_request_items WHERE request_id=:r AND reservation_active"), {"r":parent}) == 2
        assert await pg_session.scalar(text("SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL"), {"b":bid}) == 2
        with pytest.raises(GroupedRequestError):
            await service.create_draft(actor_id=rid,card_ids=ids)
        for item in items:
            await service.locate(**args,item_id=item,box_id=bid)
        assert not await pg_session.scalar(text("SELECT EXISTS(SELECT FROM archive_request_items WHERE request_id=:r AND reservation_active)"), {"r":parent})
        assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:r"), {"r":parent}) == "completed"
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_protected_grouped_fulfillment(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, archive, _, _, archivist, requester, courier = await seed_locations(pg_session)
    cards=[Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
                origin_branch_id=branch.id,current_location_id=archive.id,status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids=[c.id for c in cards]
    uid,rid,courier_id=archivist.id,requester.id,courier.id
    service=PostgreSQLGroupedRequests(pg_session)
    parent=await service.create_draft(actor_id=rid,card_ids=ids)
    await service.submit(request_id=parent,actor_id=rid)
    await service.start_processing(request_id=parent,actor_id=uid)
    pending = list(await pg_session.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r AND status='pending'"),
                                       {"r": parent}))
    await service.confirm_found(request_id=parent, actor_id=uid, item_ids=pending)
    tables="public.archive_requests,public.archive_request_items,public.shipments,public.shipment_cards,public.cards,public.grouped_fulfillment_courier_snapshot,public.domain_events"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        flow=PostgreSQLShipmentWorkflow(pg_session)
        with pytest.raises(GroupedRequestError):
            await service.create_fulfillment_draft(request_id=parent,actor_id=rid,courier_id=courier_id)
        sid=await service.create_fulfillment_draft(request_id=parent,actor_id=uid,courier_id=courier_id)
        await service.change_fulfillment_courier(shipment_id=sid,actor_id=uid,courier_id=courier_id)
        await service.handover(shipment_id=sid,actor_id=uid)
        items=list((await pg_session.scalars(text("SELECT request_item_id FROM public.shipment_cards WHERE shipment_id=:sid ORDER BY card_id"),{"sid":sid})).all())
        assert len(items)==2
        with pytest.raises(ShipmentWorkflowError):
            await flow.receive_issue(shipment_id=sid,actor_id=uid,actual_count=2)
        assert not (await flow.receive_issue(shipment_id=sid,actor_id=rid,actual_count=1))["accepted"]
        assert await pg_session.scalar(text("SELECT status FROM public.shipments WHERE id=:sid"),{"sid":sid})=="in_transit"
        assert await pg_session.scalar(text("SELECT status FROM public.archive_requests WHERE id=:id"),{"id":parent})=="processing"
        assert (await flow.receive_issue(shipment_id=sid,actor_id=rid,actual_count=2))["accepted"]
        from medarchive.services.postgresql_card_custody import PostgreSQLCardCustodyWorkflow
        custody = PostgreSQLCardCustodyWorkflow(pg_session)
        await custody.mark_external(card_id=ids[0], actor_id=rid, custody_status="at_court", organization="Суд UAT")
        await custody.return_to_central_office(card_id=ids[0], actor_id=rid, comment="Возврат")
        original = await pg_session.scalar(text("SELECT id FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'"), {"s":sid})
        with pytest.raises(ShipmentWorkflowError, match="операции"):
            await flow.correct_issue_receipt(shipment_id=sid,actor_id=rid,original_event_id=original,reason="Тест")
        assert await pg_session.scalar(text("SELECT status FROM public.archive_requests WHERE id=:id"),{"id":parent})=="completed"
        assert not await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.archive_request_items WHERE request_id=:id AND reservation_active)"),{"id":parent})
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_protected_grouped_cancel(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_cancel(uuid,uuid,text,jsonb)') IS NOT NULL")):
        pytest.skip("Target schema required")
    from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
    branch, _, archive, _, _, archivist, requester, courier = await seed_locations(pg_session)
    card=Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    pg_session.add(card)
    await pg_session.flush()
    cid,uid,rid,cr=card.id,archivist.id,requester.id,courier.id
    box=await PostgreSQLShipmentWorkflow(pg_session).create_box(location_id=archive.id,actor_id=uid,card_ids=[cid])
    bid=box.id
    service=PostgreSQLGroupedRequests(pg_session)
    draft=await service.create_draft(actor_id=rid,card_ids=[cid])
    tables="public.archive_requests,public.archive_request_items,public.shipments,public.shipment_cards,public.boxes,public.box_cycles,public.box_card_memberships,public.domain_events"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(GroupedRequestError):
            await service.cancel(request_id=draft,actor_id=uid)
        await service.cancel(request_id=draft,actor_id=rid)
        parent=await service.create_draft(actor_id=rid,card_ids=[cid])
        await service.submit(request_id=parent,actor_id=rid)
        await service.start_processing(request_id=parent,actor_id=uid)
        pending = list(await pg_session.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r AND status='pending'"),
                                           {"r": parent}))
        await service.confirm_found(request_id=parent, actor_id=uid, item_ids=pending)
        sid=await service.create_fulfillment_draft(request_id=parent,actor_id=uid,courier_id=cr)
        with pytest.raises(GroupedRequestError):
            await service.cancel(request_id=parent,actor_id=uid)
        assert await pg_session.scalar(text("""
            SELECT medarchive_grouped_cancel_command(:a,:r,chr(9),NULL,gen_random_uuid(),gen_random_uuid())
                ->>'result_code'
        """), dict(a=uid, r=parent)) == "reason"
        await service.cancel(request_id=parent,actor_id=uid,reason="Test")
        assert await pg_session.scalar(text("SELECT status FROM public.archive_requests WHERE id=:id"),{"id":parent})=="cancelled"
        assert await pg_session.scalar(text("SELECT status FROM public.shipments WHERE id=:id"),{"id":sid})=="cancelled"
        assert not await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.archive_request_items WHERE request_id=:id AND reservation_active)"),{"id":parent})
        assert await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.box_card_memberships m WHERE m.box_id=:box AND m.card_id=:card AND m.removed_at IS NULL)"),{"box":bid,"card":cid})
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_grouped_draft_ledger_replay(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_grouped_draft_command(uuid,text,uuid,uuid[],uuid,uuid)') IS NOT NULL")):
        pytest.skip("Target ledger required")
    branch, _, archive, _, _, _, requester, _ = await seed_locations(pg_session)
    card = Card(service_year=2024, card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    pg_session.add(card)
    await pg_session.flush()
    uid,cid = requester.id,card.id
    service = PostgreSQLGroupedRequests(pg_session)
    create_key,submit_key=uuid4(),uuid4()
    parent=await service.create_draft(actor_id=uid,card_ids=[cid],command_id=create_key)
    assert await service.create_draft(actor_id=uid,card_ids=[cid],command_id=create_key)==parent
    with pytest.raises(GroupedRequestError):
        await service.create_draft(actor_id=uid,card_ids=[],command_id=create_key)
    await service.submit(request_id=parent,actor_id=uid,command_id=submit_key)
    await service.submit(request_id=parent,actor_id=uid,command_id=submit_key)
    assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:id AND event_type='archive_request.submitted'"),{"id":parent})==1
    assert await pg_session.scalar(text("SELECT count(*) FROM public.command_ledger WHERE command_id IN (:a,:b)"),{"a":create_key,"b":submit_key})==2
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
