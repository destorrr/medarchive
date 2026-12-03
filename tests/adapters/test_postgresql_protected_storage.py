"""Protected archive box placement on the committed target schema."""
from datetime import date
from uuid import uuid4
import pytest
from sqlalchemy import text
from medarchive.adapters.postgresql.models import ArchiveShelf, Card
from medarchive.services.postgresql_archive_workflow import ArchiveWorkflowError, PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_protected_storage(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_storage(uuid,text,uuid[],uuid)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, archive, _, _, actor, other, _ = await seed_locations(pg_session)
    card=Card(card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),
              origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    shelves=[ArchiveShelf(section_name="Test",shelf_name=uuid4().hex,is_active=True) for _ in range(2)]
    pg_session.add_all([card,*shelves])
    await pg_session.flush()
    uid,oid,loc,cid=actor.id,other.id,archive.id,card.id
    sid1,sid2=[s.id for s in shelves]
    packing=PostgreSQLShipmentWorkflow(pg_session)
    box=await packing.create_box(location_id=loc,actor_id=uid,card_ids=[cid])
    bid=box.id
    service=PostgreSQLArchiveWorkflow(pg_session)
    tables="public.box_placements,public.domain_events"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(ArchiveWorkflowError):
            await service.place_box(box_id=bid,shelf_id=sid1,actor_id=oid)
        placement=await service.place_box(box_id=bid,shelf_id=sid1,actor_id=uid)
        assert placement.shelf_id==sid1
        moved=(await service.batch_place_boxes(box_ids=[bid],shelf_id=sid2,actor_id=uid,move=True))[0]
        assert moved.shelf_id==sid2
        with pytest.raises(ArchiveWorkflowError):
            await service.remove_box_from_shelf(box_id=bid,actor_id=uid)
        await pg_session.execute(text("RESET ROLE"))
    from medarchive.services.postgresql_dashboard_read import storage_detail, storage_rows
    from medarchive.services.postgresql_shipment_workflow import ShipmentWorkflowError
    assert not (await storage_detail(pg_session,bid))["box"]["can_write_off"]
    with pytest.raises(ShipmentWorkflowError):
        await packing.write_off_box(box_id=bid,actor_id=uid)
    await packing.remove_card_from_box(box_id=bid,card_id=cid,actor_id=uid,preserve_archive_placement=True)
    assert not (await storage_detail(pg_session,bid))["box"]["can_write_off"]
    with pytest.raises(ShipmentWorkflowError):
        await packing.write_off_box(box_id=bid,actor_id=uid)
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        removed=await service.remove_box_from_shelf(box_id=bid,actor_id=uid)
        assert removed.removed_at is not None
        assert (await storage_detail(pg_session,bid))["box"]["can_write_off"]
        result=await packing.write_off_box(box_id=bid,actor_id=uid)
        assert result.status=="written_off"
        assert await storage_detail(pg_session,bid) is None
        assert bid not in [r["id"] for r in await storage_rows(pg_session)]
        assert await pg_session.scalar(text("SELECT count(*) FROM public.box_placements WHERE box_id=:b AND removed_at IS NOT NULL"),{"b":bid}) == 2
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:b AND event_type='box.written_off'"),{"b":bid}) == 1
        fresh=await packing.create_box(location_id=loc,actor_id=uid)
        assert (await storage_detail(pg_session,fresh.id))["box"]["can_write_off"]
        assert (await packing.write_off_box(box_id=fresh.id,actor_id=uid)).status=="written_off"
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_placement_correction_requires_permission_and_reservation(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_correct_placement(uuid,uuid,uuid,text)') IS NOT NULL")):
        pytest.skip("Target correction migration required")
    branch, _, archive, _, _, actor, other, _ = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    shelves = [ArchiveShelf(section_name="Test",shelf_name=uuid4().hex,is_active=True) for _ in range(2)]
    pg_session.add_all([card,*shelves])
    await pg_session.flush()
    uid, loc, cid = actor.id, archive.id, card.id
    sid1,sid2 = [s.id for s in shelves]
    box = await PostgreSQLShipmentWorkflow(pg_session).create_box(location_id=loc,actor_id=uid,card_ids=[cid])
    bid = box.id
    service = PostgreSQLArchiveWorkflow(pg_session)
    await service.place_box(box_id=bid,shelf_id=sid1,actor_id=uid)
    with pytest.raises(ArchiveWorkflowError,match="полномочия"):
        await service.correct_placement(box_id=bid,shelf_id=sid2,actor_id=uid,reason_code="wrong_shelf")
    with pytest.raises(ArchiveWorkflowError):
        await service.correct_placement(box_id=bid,shelf_id=sid2,actor_id=other.id,reason_code="wrong_shelf")
    with pytest.raises(ArchiveWorkflowError,match="причину"):
        await service.correct_placement(box_id=bid,shelf_id=sid2,actor_id=uid,reason_code="invalid")
    assert await pg_session.scalar(text("SELECT count(*) FROM public.box_placements WHERE box_id=:b AND removed_at IS NULL AND shelf_id=:s"),{"b":bid,"s":sid1}) == 1


@pytest.mark.asyncio
async def test_placement_correction_with_active_reservation(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_correct_placement(uuid,uuid,uuid,text)') IS NOT NULL")):
        pytest.skip("Target correction migration required")
    from medarchive.adapters.postgresql.models import User
    from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
    from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
    branch, _, archive, _, _, actor, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex,password_hash="x",full_name="Test admin",role="admin",is_active=True)
    card = Card(card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    shelves = [ArchiveShelf(section_name="Test",shelf_name=uuid4().hex,is_active=True) for _ in range(2)]
    pg_session.add_all([admin,card,*shelves])
    await pg_session.flush()
    uid,rid,aid,loc,cid = actor.id,requester.id,admin.id,archive.id,card.id
    sid1,sid2 = [s.id for s in shelves]
    box = await PostgreSQLShipmentWorkflow(pg_session).create_box(location_id=loc,actor_id=uid,card_ids=[cid])
    bid = box.id
    service = PostgreSQLArchiveWorkflow(pg_session)
    original = await service.place_box(box_id=bid,shelf_id=sid1,actor_id=uid)
    old_id = original.id
    await PostgreSQLAdminService(pg_session).set_permission(uid,code="placement_correct",enabled=True,actor_id=aid)
    with pytest.raises(ArchiveWorkflowError,match="обычное"):
        await service.correct_placement(box_id=bid,shelf_id=sid2,actor_id=uid,reason_code="wrong_shelf")
    grouped = PostgreSQLGroupedRequests(pg_session)
    parent = await grouped.create_draft(actor_id=rid,card_ids=[cid])
    await grouped.submit(request_id=parent,actor_id=rid)
    tables = "public.box_placements,public.domain_events,public.archive_requests,public.archive_request_items,public.box_cycles,public.box_card_memberships,public.cards,public.boxes"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(ArchiveWorkflowError):
            await service.move_box(box_id=bid,shelf_id=sid2,actor_id=uid)
        corrected = await service.correct_placement(box_id=bid,shelf_id=sid2,actor_id=uid,reason_code="wrong_shelf")
        assert corrected.shelf_id == sid2 and corrected.id != old_id
        assert await pg_session.scalar(text("SELECT removed_at IS NOT NULL FROM public.box_placements WHERE id=:id"),{"id":old_id})
        assert await pg_session.scalar(text("SELECT status FROM public.archive_requests WHERE id=:id"),{"id":parent}) == "submitted"
        assert await pg_session.scalar(text("SELECT reservation_active FROM public.archive_request_items WHERE request_id=:id"),{"id":parent})
        assert await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.box_card_memberships m JOIN public.box_cycles c ON c.id=m.box_cycle_id WHERE c.box_id=:b AND m.card_id=:c AND m.removed_at IS NULL AND c.ended_at IS NULL)"),{"b":bid,"c":cid})
        assert await pg_session.scalar(text("SELECT current_location_id FROM public.cards WHERE id=:id"),{"id":cid}) == loc
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:b AND event_type='box.placement_corrected' AND payload->>'reason_code'='wrong_shelf'"),{"b":bid}) == 1
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_repack_into_new_box_atomic(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, archive, _, _, actor, _, _ = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    shelf = ArchiveShelf(section_name="Test",shelf_name=uuid4().hex,is_active=True)
    pg_session.add_all([card,shelf])
    await pg_session.flush()
    uid,loc,cid,sid = actor.id,archive.id,card.id,shelf.id
    workflow = PostgreSQLShipmentWorkflow(pg_session)
    source = await workflow.create_box(location_id=loc,actor_id=uid,card_ids=[cid])
    bid = source.id
    placement = await PostgreSQLArchiveWorkflow(pg_session).place_box(box_id=bid,shelf_id=sid,actor_id=uid)
    pid = placement.id
    count = await pg_session.scalar(text("SELECT count(*) FROM public.boxes"))
    from medarchive.services.postgresql_shipment_workflow import ShipmentWorkflowError
    with pytest.raises(ShipmentWorkflowError):
        await workflow.repack_archive_cards(source_box_id=bid,target_box_id=None,card_ids=[cid,uuid4()],actor_id=uid)
    assert await pg_session.scalar(text("SELECT count(*) FROM public.boxes")) == count
    key=uuid4()
    if await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_repack_command(uuid,uuid,uuid,uuid[],uuid,uuid)') IS NOT NULL")):
        await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
        await pg_session.execute(text("GRANT SELECT ON public.boxes TO medarchive_runtime"))
        await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.boxes,public.box_cycles,public.box_card_memberships,public.cards,public.domain_events FROM medarchive_runtime"))
        async with pg_session.begin_nested():
            await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
            await workflow.repack_archive_cards(source_box_id=bid,target_box_id=None,card_ids=[cid],actor_id=uid,command_id=key)
            await workflow.repack_archive_cards(source_box_id=bid,target_box_id=None,card_ids=[cid],actor_id=uid,command_id=key)
            await pg_session.execute(text("RESET ROLE"))
    else:
        await workflow.repack_archive_cards(source_box_id=bid,target_box_id=None,card_ids=[cid],actor_id=uid)
    assert await pg_session.scalar(text("SELECT count(*) FROM public.boxes")) == count+1
    target = await pg_session.scalar(text("SELECT c.box_id FROM public.box_cycles c JOIN public.box_card_memberships m ON m.box_cycle_id=c.id WHERE m.card_id=:cid AND m.removed_at IS NULL AND c.ended_at IS NULL"),{"cid":cid})
    assert target is not None and target != bid
    assert await pg_session.scalar(text("SELECT removed_at IS NULL FROM public.box_placements WHERE id=:id"),{"id":pid})
    assert not await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.box_cycles WHERE box_id=:b AND ended_at IS NULL)"),{"b":bid})
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_retired_individual_placement_database_guard(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_retired_card_placement()') IS NOT NULL")):
        pytest.skip("Target retirement migration required")
    from sqlalchemy.exc import IntegrityError
    branch, _, archive, _, _, actor, _, _ = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex,full_name="Synthetic patient",date_of_birth=date(1980,1,1),origin_branch_id=branch.id,current_location_id=archive.id,status="active")
    shelf = ArchiveShelf(section_name="Test",shelf_name=uuid4().hex,is_active=True)
    pg_session.add_all([card,shelf])
    await pg_session.flush()
    cid,sid,uid = card.id,shelf.id,actor.id
    with pytest.raises(IntegrityError, match="Individual card placement is retired"):
        async with pg_session.begin_nested():
            await pg_session.execute(text("INSERT INTO public.card_placements(card_id,shelf_id,placed_by) VALUES(:c,:s,:u)"),{"c":cid,"s":sid,"u":uid})
    assert not await pg_session.scalar(text("SELECT EXISTS(SELECT 1 FROM public.card_placements WHERE card_id=:c)"),{"c":cid})
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
