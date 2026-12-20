"""0074: exercise final ACL and deferred invariants at each physical boundary."""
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
    await boundary(db)
    pending = list(await db.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:p AND status='pending'"),
                                    {"p": parent}))
    assert len(pending) == 2
    await requests.confirm_found(**args, item_ids=pending)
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
    latest = await db.scalar(text("SELECT max(id) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'"), {"s": sid})
    assert latest != original
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_issue_receipt(**receipt, original_event_id=latest, reason="Повторная коррекция")
    await parent_status("completed", 0)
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
        if target == central:
            # F49: the transport box is retired. A fresh box is needed for the
            # independent central-to-archive movement.
            assert await db.scalar(text("SELECT status FROM boxes WHERE id=:b"), {"b": bid}) == "written_off"
            assert not await db.scalar(text("SELECT EXISTS(SELECT FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL)"), {"b": bid})
            bid = (await flow.create_box(location_id=central.id, actor_id=office.id, card_ids=ids[:2])).id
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
    await service.confirm_found(**args, item_ids=[items[c] for c in ids[:2]])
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
            SELECT card_id,status FROM archive_request_items WHERE request_id=:p AND reservation_active=(status='not_found')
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


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_missing_card_hold_and_cancelled_snapshots(pg_session, cancel):
    from medarchive.adapters.postgresql.models import ArchiveShelf
    from medarchive.services.postgresql_archive_workflow import ArchiveWorkflowError, PostgreSQLArchiveWorkflow

    db = pg_session
    origin, _, archive, _, author, worker, office, courier = await seed_locations(db)
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic picking",
                  date_of_birth=date(1985, 1, 1), origin_branch_id=origin.id,
                  current_location_id=archive.id, status="active") for _ in range(4)]
    shelf = ArchiveShelf(section_name="Synthetic", shelf_name=uuid4().hex[:6], is_active=True)
    db.add_all([shelf, *cards])
    await db.flush()
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    req = PostgreSQLGroupedRequests(db)
    flow = PostgreSQLShipmentWorkflow(db)
    storage = PostgreSQLArchiveWorkflow(db)
    stock = dict(location_id=archive.id, actor_id=worker.id)
    box = await flow.create_box(**stock, card_ids=[c.id for c in cards[:3]])
    other = await flow.create_box(**stock)
    await storage.place_box(box_id=box.id, shelf_id=shelf.id, actor_id=worker.id)
    rid = await req.create_draft(actor_id=office.id, card_ids=[c.id for c in cards[:3]])
    await req.submit(request_id=rid, actor_id=office.id)
    args = dict(actor_id=worker.id, request_id=rid)
    await req.start_processing(**args)
    await boundary(db)
    items = dict((await db.execute(text("SELECT card_id,id FROM archive_request_items WHERE request_id=:r"),
                                   {"r": rid})).all())
    a, b, missing = [items[c.id] for c in cards[:3]]

    async def members():
        return set(await db.scalars(text("SELECT card_id FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL"),
                                    {"b":box.id}))

    assert not await db.scalar(text("""
        SELECT has_function_privilege('medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text)','EXECUTE')
           OR has_table_privilege('archive_request_items','UPDATE') OR has_table_privilege('shipments','UPDATE')
    """))
    for selection in ([], [a, a], [a, uuid4()]):
        with pytest.raises(GroupedRequestError):
            await req.confirm_found(**args, item_ids=selection)
    with pytest.raises(GroupedRequestError):
        await req.confirm_found(actor_id=author.id, request_id=rid, item_ids=[a])
    assert await members() == {c.id for c in cards[:3]}
    await req.mark_not_found(**args, item_id=missing)
    await req.mark_not_found(**args, item_id=a)
    await req.restore_item(**args, item_id=a)
    assert await members() == {cards[1].id, cards[2].id}
    draft = dict(**args, courier_id=courier.id)
    with pytest.raises(GroupedRequestError, match="обработку"):
        await req.create_fulfillment_draft(**draft)
    key = uuid4()
    for _ in range(2):
        await req.confirm_found(**args, item_ids=[b], command_id=key)
    with pytest.raises(GroupedRequestError):
        await req.confirm_found(**args, item_ids=[missing], command_id=key)
    assert await members() == {cards[2].id}
    await boundary(db)

    first = await req.create_fulfillment_draft(**draft)
    await boundary(db)
    with pytest.raises(GroupedRequestError):
        await req.restore_item(**args, item_id=missing)
    with pytest.raises(GroupedRequestError):
        await req.reopen(request_id=rid, actor_id=office.id, shipment_id=first)
    key = uuid4()
    for _ in range(2):
        await req.reopen(**args, shipment_id=first, command_id=key)
    await boundary(db)
    with pytest.raises(GroupedRequestError):
        await req.handover(actor_id=worker.id, shipment_id=first)
    await req.remove_item(**args, item_id=b, target_box_id=other.id, comment="Повторная проверка")
    second = await req.create_fulfillment_draft(**draft)
    await boundary(db)
    assert second != first
    rows = (await db.execute(text("""
        SELECT s.id,s.shipment_number,s.status,count(*) FROM shipments s JOIN shipment_cards sc ON sc.shipment_id=s.id
        WHERE s.request_id=:r GROUP BY s.id ORDER BY s.shipment_number
    """), {"r":rid})).all()
    assert len(rows) == 2 and rows[0][1] < rows[1][1]
    assert [(r[0],r[2],r[3]) for r in rows] == [(first,"cancelled",2),(second,"draft",1)]
    with pytest.raises(GroupedRequestError):
        await req.locate(**args, item_id=missing, box_id=box.id)
    if cancel:
        await req.cancel(**args, reason="Отмена после повторной подготовки")
        assert await members() == {cards[0].id, cards[2].id}
    else:
        await req.handover(actor_id=worker.id, shipment_id=second)
        with pytest.raises(GroupedRequestError):
            await req.reopen(**args, shipment_id=second)
        with pytest.raises(GroupedRequestError):
            await req.create_fulfillment_draft(**draft)
        await flow.receive_issue(actor_id=office.id, shipment_id=second, actual_count=1)
    await boundary(db)
    assert await db.scalar(text("SELECT count(*) FROM shipments WHERE request_id=:r AND handed_over_at IS NOT NULL"),
                           {"r":rid}) == int(not cancel)
    assert await db.scalar(text("SELECT count(*) FROM box_placements WHERE box_id=:b AND removed_at IS NULL"),
                           {"b":box.id}) == 1
    with pytest.raises(ArchiveWorkflowError):
        await storage.remove_box_from_shelf(box_id=box.id, actor_id=worker.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.write_off_box(box_id=box.id, actor_id=worker.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.add_card_to_box(actor_id=worker.id, box_id=box.id, card_id=cards[3].id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.remove_card_from_box(actor_id=worker.id, box_id=box.id, card_id=cards[2].id,
                                       preserve_archive_placement=True)
    with pytest.raises(ShipmentWorkflowError):
        await flow.repack_archive_cards(actor_id=worker.id, source_box_id=box.id,
                                        target_box_id=other.id, card_ids=[cards[2].id])
    with pytest.raises(GroupedRequestError):
        await req.create_draft(actor_id=author.id, card_ids=[cards[2].id])
    with pytest.raises(GroupedRequestError):
        await req.locate(**args, item_id=missing, box_id=uuid4())
    assert cards[2].id in await members()
    key = uuid4()
    for _ in range(2):
        await req.locate(**args, item_id=missing, box_id=other.id, command_id=key)
    assert cards[2].id not in await members()
    assert await db.scalar(text("SELECT box_id FROM box_card_memberships WHERE card_id=:c AND removed_at IS NULL"),
                           {"c":cards[2].id}) == other.id
    assert await db.scalar(text("SELECT status FROM archive_requests WHERE id=:r"), {"r":rid}) == (
        "cancelled" if cancel else "completed")
    assert await db.scalar(text("""
        SELECT count(*) FROM domain_events WHERE aggregate_id=:r AND event_type='archive_request.card_located'
    """), {"r":rid}) == 1
    if not cancel:
        event = await db.scalar(text("""
            SELECT id FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'
        """), {"s": second})
        with pytest.raises(ShipmentWorkflowError):
            await flow.correct_issue_receipt(shipment_id=second, actor_id=office.id,
                                             original_event_id=event, reason="После обнаружения")
    await flow.add_card_to_box(actor_id=worker.id, box_id=box.id, card_id=cards[3].id)
    assert await req.create_draft(actor_id=author.id, card_ids=[cards[2].id]) != rid
    await boundary(db)


@pytest.mark.asyncio
async def test_box_route_is_not_a_client_choice(pg_session):
    db = pg_session
    origin, source, archive, office, actor, _, _, courier = await seed_locations(db)
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic route",
                  date_of_birth=date(1985, 1, 1), origin_branch_id=origin.id,
                  current_location_id=source.id, status="active") for _ in range(2)]
    db.add_all(cards)
    await db.flush()
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    flow = PostgreSQLShipmentWorkflow(db)
    args = dict(location_id=source.id, actor_id=actor.id)
    initial = await flow.create_box(**args, service_year=2024, card_ids=[cards[0].id])
    mixed = await flow.create_box(**args, card_ids=[cards[1].id])
    valid = []
    for destination, good, wrong in [(archive, initial, mixed), (office, mixed, initial)]:
        draft = await flow.create_draft(from_location_id=source.id, to_location_id=destination.id,
                                        issued_by=actor.id, courier_id=courier.id)
        with pytest.raises(ShipmentWorkflowError):
            await flow.add_box(shipment_id=draft.id, actor_id=actor.id, box_id=wrong.id)
        with pytest.raises(ShipmentWorkflowError):
            await flow.edit_box_draft(shipment_id=draft.id, actor_id=actor.id, courier_id=courier.id,
                                      box_ids=[good.id, wrong.id])
        assert not await db.scalar(text("SELECT count(*) FROM shipment_boxes WHERE shipment_id=:s"), {"s":draft.id})
        valid.append((draft, good))
    for draft, good in valid:
        await flow.add_box(shipment_id=draft.id, actor_id=actor.id, box_id=good.id)
        await flow.hand_over(shipment_id=draft.id, actor_id=actor.id)
        with pytest.raises(ShipmentWorkflowError):
            await flow.edit_box_draft(shipment_id=draft.id, actor_id=actor.id, courier_id=courier.id, box_ids=[good.id])
    await boundary(db)


@pytest.mark.asyncio
async def test_f49_central_receipt_unpack_retire_and_compensate(pg_session):
    from medarchive.services.postgresql_card_custody import PostgreSQLCardCustodyWorkflow

    db = pg_session
    origin, branch, archive, central, author, worker, office, courier = await seed_locations(db)
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic F49",
                  date_of_birth=date(1985, 1, 1), origin_branch_id=origin.id,
                  current_location_id=branch.id, status="active") for _ in range(3)]
    db.add_all(cards)
    await db.flush()
    ids = [c.id for c in cards]
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    flow = PostgreSQLShipmentWorkflow(db)
    custody = PostgreSQLCardCustodyWorkflow(db)
    first = await flow.create_box(location_id=branch.id, actor_id=author.id, card_ids=ids[:2])
    second = await flow.create_box(location_id=branch.id, actor_id=author.id, card_ids=ids[2:])
    sid = (await flow.create_draft(from_location_id=branch.id, to_location_id=central.id,
                                   courier_id=courier.id, issued_by=author.id)).id
    for box in (first, second):
        await flow.add_box(shipment_id=sid, box_id=box.id, actor_id=author.id)
    await flow.hand_over(shipment_id=sid, actor_id=author.id)
    await boundary(db)
    manifest = (await db.execute(text("SELECT card_id,box_id FROM shipment_cards WHERE shipment_id=:s ORDER BY card_id"),
                                 {"s": sid})).all()

    async def members(box):
        return set(await db.scalars(text("SELECT card_id FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL"),
                                    {"b": box.id}))

    async def status(box):
        return await db.scalar(text("SELECT status FROM boxes WHERE id=:b"), {"b": box.id})

    async def original(box):
        return await db.scalar(text("""
            SELECT max(id) FROM domain_events WHERE aggregate_type='shipment' AND aggregate_id=:s
            AND event_type='shipment.box_received' AND payload->>'box_id'=:b
        """), {"s": sid, "b": str(box.id)})

    receive = dict(shipment_id=sid, box_id=first.id, actor_id=office.id)
    assert not (await flow.receive_box(**receive, actual_count=1))["accepted"]
    assert not (await flow.receive_box(**receive, actual_count=2, composition_mismatch=True))["accepted"]
    assert await members(first) == set(ids[:2])
    assert await status(first) == "active"
    with pytest.raises(ShipmentWorkflowError):
        await flow.receive_box(shipment_id=sid, box_id=first.id, actor_id=worker.id, actual_count=2)
    key = uuid4()
    for _ in range(2):
        assert (await flow.receive_box(**receive, actual_count=2, command_id=key))["accepted"]
    await boundary(db)
    assert await status(first) == "written_off"
    assert not await members(first)
    assert await members(second) == {ids[2]}
    assert await status(second) == "active"
    owners = await current_responsibilities(db, Card, ids)
    assert [owners[i].subject_id for i in ids] == [central.id, central.id, courier.id]
    first_receipt = await original(first)
    correction = dict(**receive, original_event_id=first_receipt, reason_code="erroneous_confirmation")
    key = uuid4()
    for _ in range(2):
        await flow.correct_box_receipt(**correction, command_id=key)
    await boundary(db)
    assert await status(first) == "active"
    assert await members(first) == set(ids[:2])
    assert all(r.subject_id == courier.id for r in (await current_responsibilities(db, Card, ids)).values())
    assert await db.scalar(text("SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NOT NULL"), {"b": first.id}) == 2
    assert (await flow.receive_box(**receive, actual_count=2))["accepted"]
    assert (await flow.receive_box(shipment_id=sid, box_id=second.id, actor_id=office.id, actual_count=1))["accepted"]
    await boundary(db)
    assert not await members(first) and not await members(second)
    assert await status(first) == await status(second) == "written_off"
    assert (await db.execute(text("SELECT card_id,box_id FROM shipment_cards WHERE shipment_id=:s ORDER BY card_id"), {"s": sid})).all() == manifest
    assert await db.scalar(text("SELECT count(*) FROM domain_events WHERE aggregate_type='box' AND aggregate_id=:b AND event_type='box.written_off'"), {"b": first.id}) == 2
    assert await db.scalar(text("SELECT count(*) FROM domain_events WHERE aggregate_type='box' AND aggregate_id=:b AND event_type='box.writeoff_reversed'"), {"b": first.id}) == 1

    # No manual extraction; even a completed round trip invalidates correction.
    await custody.mark_external(card_id=ids[0], actor_id=office.id,
                                custody_status="at_external_organization", organization="Synthetic partner")
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_box_receipt(**{**correction, "original_event_id": await original(first)})
    await custody.return_to_central_office(card_id=ids[0], actor_id=office.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_box_receipt(**{**correction, "original_event_id": await original(first)})
    fresh = await flow.create_box(location_id=central.id, actor_id=office.id, card_ids=ids[2:])
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_box_receipt(shipment_id=sid, box_id=second.id, actor_id=office.id,
            original_event_id=await original(second), reason_code="erroneous_confirmation")
    await flow.remove_card_from_box(box_id=fresh.id, card_id=ids[2], actor_id=office.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_box_receipt(shipment_id=sid, box_id=second.id, actor_id=office.id,
            original_event_id=await original(second), reason_code="erroneous_confirmation")
    await boundary(db)
    async with db.begin_nested() as sp:
        with pytest.raises(DBAPIError):
            await db.execute(text("UPDATE boxes SET status='active' WHERE id=:b"), {"b": first.id})
        await sp.rollback()
