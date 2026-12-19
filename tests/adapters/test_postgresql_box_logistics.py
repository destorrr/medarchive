"""0073: exercise final ACL and deferred invariants at each physical boundary."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from medarchive.adapters.postgresql.models import Box, Branch, Card, User
from medarchive.services.postgresql_dashboard_read import movement_series
from medarchive.services.postgresql_grouped_requests import GroupedRequestError, PostgreSQLGroupedRequests
from medarchive.services.postgresql_responsibility import current_responsibilities
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow, ShipmentWorkflowError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


async def boundary(db):
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await db.execute(text("SET CONSTRAINTS ALL DEFERRED"))


@pytest.mark.asyncio
async def test_branch_request_correction_and_independent_transfer(pg_session):
    db = pg_session
    origin, branch, archive, central, author, worker, office, courier = await seed_locations(db)
    other = Branch(id=uuid4(), code=uuid4().hex[:8], name="Synthetic second branch")
    db.add(other)
    await db.flush()
    outsider = User(username=uuid4().hex, password_hash="x", full_name="Synthetic other branch",
                    role="branch", branch_id=other.id, is_active=True)
    db.add(outsider)
    cards = [Card(service_year=2023, card_number=uuid4().hex, full_name="Synthetic test",
                  date_of_birth=date(1990, 3, 5), origin_branch_id=org.id,
                  current_location_id=archive.id, status="active") for org in (origin, origin, other)]
    db.add_all(cards)
    await db.flush()
    ids = [card.id for card in cards]
    flow = PostgreSQLShipmentWorkflow(db)
    requests = PostgreSQLGroupedRequests(db)
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    assert await db.scalar(text("""
        SELECT to_regprocedure('medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,jsonb,uuid,uuid)') IS NULL
           AND NOT has_function_privilege('medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid)', 'EXECUTE')
           AND NOT has_function_privilege('medarchive_validate_issue(uuid)', 'EXECUTE')
           AND NOT has_function_privilege('medarchive_issue_reopened(uuid)', 'EXECUTE')
    """))
    for source, target, actor in [(central, branch, office), (archive, branch, worker),
                                  (archive, central, worker), (branch, branch, author)]:
        with pytest.raises(ShipmentWorkflowError):
            await flow.create_draft(from_location_id=source.id, to_location_id=target.id,
                                    issued_by=actor.id, courier_id=courier.id)
    with pytest.raises(GroupedRequestError):
        await requests.create_draft(actor_id=author.id, card_ids=ids)
    parent = await requests.create_draft(actor_id=author.id, card_ids=ids[:2])
    with pytest.raises(GroupedRequestError):
        await requests.create_draft(actor_id=office.id, card_ids=ids[:1])
    await requests.submit(actor_id=author.id, request_id=parent)
    args = dict(actor_id=worker.id, request_id=parent)
    bid = uuid4()
    with pytest.raises(GroupedRequestError):
        await requests.create_fulfillment_draft(**args, courier_id=courier.id)
    await requests.start_processing(**args)
    key = uuid4()
    for _ in range(2):
        sid = await requests.create_fulfillment_draft(**args, courier_id=courier.id, command_id=key)
    assert not await db.scalar(text("SELECT EXISTS(SELECT FROM shipment_boxes WHERE shipment_id=:s)"), {"s": sid})
    assert await db.scalar(text("SELECT count(*) FROM shipment_cards WHERE shipment_id=:s AND box_id IS NULL"), {"s": sid}) == 2
    assert all(r.subject_id == archive.id for r in (await current_responsibilities(db, Card, ids[:2])).values())
    await boundary(db)
    await requests.handover(shipment_id=sid, actor_id=worker.id)
    await boundary(db)

    async def responsible(subject, boxed=False):
        for model, objects in ([(Box, [bid])] if boxed else []) + [(Card, ids[:2])]:
            result = await current_responsibilities(db, model, objects)
            assert all(result[obj].subject_id == subject.id for obj in objects)

    async def parent_status(status, reserved):
        assert await db.scalar(text("SELECT status FROM archive_requests WHERE id=:p"), {"p": parent}) == status
        assert await db.scalar(text("SELECT count(*) FROM archive_request_items WHERE request_id=:p AND reservation_active"),
                               {"p": parent}) == reserved

    await responsible(courier)
    for action in ["receive", "receive_box"]:
        assert (await db.scalar(text("""
            SELECT medarchive_shipment_transport_command(:a,:act,:s,:b,gen_random_uuid(),gen_random_uuid())->>'result_code'
        """), dict(a=author.id, act=action, s=sid, b=bid))) != "success"
    assert await db.scalar(text("""SELECT medarchive_grouped_fulfill_command(
        :a,'receive',NULL,:s,NULL,gen_random_uuid(),gen_random_uuid())->>'result_code'"""),
        dict(a=author.id, s=sid)) != "success"
    async with db.begin_nested() as sp:
        with pytest.raises(DBAPIError):
            await db.execute(text("DELETE FROM shipment_cards WHERE shipment_id=:s"), {"s": sid})
        await sp.rollback()
    for actor in (office, author):
        with pytest.raises(ShipmentWorkflowError):
            await flow.receive_box(shipment_id=sid, box_id=bid, actor_id=actor.id, actual_count=2)
    assert await db.scalar(text("""
        SELECT medarchive_issue_receipt_command(:a,:s,2,NULL,NULL,NULL,gen_random_uuid(),gen_random_uuid())
            ->>'result_code'
    """), dict(a=author.id, s=sid)) == "invalid"

    async def totals(route):
        series = await movement_series(db, route=route)
        return [s["total"] for s in series] + [series[0]["mismatches"], series[0]["corrections"]]

    baseline = await totals("archive_branch")

    async def check_receipt(accepted, mismatches, corrections):
        current = await totals("archive_branch")
        assert [x-y for x, y in zip(current, baseline)] == [0, 0, accepted*2, mismatches, corrections]

    with pytest.raises(GroupedRequestError):
        await requests.cancel(**args, reason="После передачи")
    for actor in (office, outsider):
        with pytest.raises(ShipmentWorkflowError):
            await flow.receive_issue(shipment_id=sid, actor_id=actor.id, actual_count=2)
    receipt = dict(shipment_id=sid, actor_id=author.id)
    key = uuid4()
    for _ in range(2):
        result = await flow.receive_issue(**receipt, actual_count=1, command_id=key)
        assert not result["accepted"] and result["expected"] == 2
    with pytest.raises(ShipmentWorkflowError):
        await flow.receive_issue(**receipt, actual_count=2, command_id=key)
    assert not (await flow.receive_issue(**receipt, actual_count=2, composition_mismatch=True))["accepted"]
    await responsible(courier)
    await parent_status("processing", 2)
    assert (await flow.receive_issue(**receipt, actual_count=2))["accepted"]
    await boundary(db)
    await parent_status("completed", 0)
    await responsible(branch)
    await check_receipt(1, 2, 0)
    original = await db.scalar(text("""
        SELECT id FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'
    """), {"s": sid})
    assert await db.scalar(text("""
        SELECT medarchive_issue_receipt_command(:a,:s,NULL,NULL,:event,chr(9),gen_random_uuid(),gen_random_uuid())
            ->>'result_code'
    """), dict(a=author.id, s=sid, event=original)) == "invalid"
    key = uuid4()
    for _ in range(2):
        await flow.correct_issue_receipt(**receipt, original_event_id=original,
                                         reason="Ошибочное подтверждение", command_id=key)
    await boundary(db)
    await responsible(courier)
    await parent_status("processing", 2)
    await check_receipt(0, 2, 1)
    assert not (await flow.receive_issue(**receipt, actual_count=3))["accepted"]
    assert (await flow.receive_issue(**receipt, actual_count=2))["accepted"]
    await boundary(db)
    await parent_status("completed", 0)
    await responsible(branch)
    assert await db.scalar(text("""
        SELECT count(*) FROM shipment_cards sc JOIN domain_events e ON e.id=:event
        WHERE sc.shipment_id=:s AND sc.received_at=e.occurred_at AND sc.received_by=e.actor_user_id
    """), dict(s=sid, event=original)) == 2
    assert await db.scalar(text("""
        SELECT count(*) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.cards_counted'
    """), {"s": sid}) == 5
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_issue_receipt(**receipt, original_event_id=original, reason="Устаревшая приёмка")
    bid = (await flow.create_box(location_id=branch.id, actor_id=author.id, card_ids=ids[:2])).id
    for source, target, actor, receiver in [(branch, central, author, office), (central, archive, office, worker)]:
        route = "branch_co" if source == branch else "co_to_archive"
        before = await totals(route)
        draft = await flow.create_draft(from_location_id=source.id, to_location_id=target.id,
                                        issued_by=actor.id, courier_id=courier.id)
        await flow.add_box(shipment_id=draft.id, box_id=bid, actor_id=actor.id)
        await flow.hand_over(shipment_id=draft.id, actor_id=actor.id)
        await boundary(db)
        await responsible(courier, boxed=True)
        assert (await flow.receive_box(shipment_id=draft.id, box_id=bid, actor_id=receiver.id,
                                       actual_count=2))["accepted"]
        await boundary(db)
        await responsible(target, boxed=True)
        assert [x-y for x, y in zip(await totals(route), before)] == [1, 2, 2, 0, 0]
        await parent_status("completed", 0)
    await check_receipt(1, 3, 1)
    latest = await db.scalar(text("""
        SELECT max(id) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'
    """), {"s": sid})
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_issue_receipt(**receipt, original_event_id=latest, reason="Ошибочное подтверждение")
    await parent_status("completed", 0)
    await responsible(archive, boxed=True)
    await db.execute(text("RESET ROLE"))
    async with db.begin_nested() as sp:
        with pytest.raises(DBAPIError):
            await db.execute(text("DELETE FROM shipment_cards WHERE shipment_id=:s"), {"s": sid})
        await sp.rollback()


@pytest.mark.asyncio
async def test_issue_all_ready_only_and_preserve_other_results(pg_session):
    db = pg_session
    origin, _, archive, central, _, worker, office, courier = await seed_locations(db)
    cards = [Card(service_year=2023, card_number=uuid4().hex, full_name="Synthetic test",
                  date_of_birth=date(1990, 3, 5), origin_branch_id=origin.id,
                  current_location_id=archive.id, status="active") for _ in range(4)]
    db.add_all(cards)
    await db.flush()
    ids = [card.id for card in cards]
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    service = PostgreSQLGroupedRequests(db)
    flow = PostgreSQLShipmentWorkflow(db)
    box = await flow.create_box(location_id=archive.id, actor_id=worker.id, card_ids=ids)
    parent = await service.create_draft(actor_id=office.id, card_ids=ids)
    await service.submit(request_id=parent, actor_id=office.id)
    args = dict(request_id=parent, actor_id=worker.id)
    await service.start_processing(**args)
    items = dict((await db.execute(text("""
        SELECT card_id,id FROM archive_request_items WHERE request_id=:p
    """), dict(p=parent))).all())
    await service.mark_not_found(**args, item_id=items[ids[2]])
    await service.remove_item(**args, item_id=items[ids[3]], target_box_id=box.id, comment="Возврат")
    sid = await service.create_fulfillment_draft(**args, courier_id=courier.id)
    issued = await db.scalars(text("SELECT card_id FROM shipment_cards WHERE shipment_id=:s"), {"s": sid})
    assert set(issued) == set(ids[:2])
    with pytest.raises(GroupedRequestError):
        await service.mark_not_found(**args, item_id=items[ids[0]])
    await boundary(db)
    await service.handover(shipment_id=sid, actor_id=worker.id)
    await boundary(db)
    receipt = dict(shipment_id=sid, actor_id=office.id)
    assert not (await flow.receive_issue(**receipt, actual_count=4))["accepted"]
    for attempt in range(2):
        assert (await flow.receive_issue(**receipt, actual_count=2))["accepted"]
        await boundary(db)
        outcomes = dict((await db.execute(text("""
            SELECT card_id,status FROM archive_request_items WHERE request_id=:p AND NOT reservation_active
        """), dict(p=parent))).all())
        assert outcomes == dict(zip(ids, ["completed", "completed", "not_found", "removed_by_archive"]))
        owners = await current_responsibilities(db, Card, ids)
        assert [owners[c].subject_id for c in ids] == [central.id, central.id, archive.id, archive.id]
        if attempt == 0:
            original = await db.scalar(text("""
                SELECT id FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'
            """), dict(s=sid))
            await flow.correct_issue_receipt(**receipt, original_event_id=original, reason="Контрольная сверка")
            await boundary(db)
            assert await db.scalar(text("""
                SELECT count(*) FROM archive_request_items WHERE request_id=:p AND reservation_active
            """), dict(p=parent)) == 4
