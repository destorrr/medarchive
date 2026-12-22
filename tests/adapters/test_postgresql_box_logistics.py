"""0076: exercise final ACL and deferred invariants at each physical boundary."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from medarchive.adapters.postgresql.models import Box, Branch, Card, User
from medarchive.services.postgresql_card_custody import PostgreSQLCardCustodyWorkflow
from medarchive.services.postgresql_dashboard_read import movement_series
from medarchive.services.postgresql_history import page as history_page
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
        if source == central:
            assert await db.scalar(text("SELECT status FROM boxes WHERE id=:b"), {"b":bid}) == "written_off"
            assert not await db.scalar(text("""
                SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL
            """), {"b":bid})
            bid = (await flow.create_box(location_id=central.id, actor_id=office.id, card_ids=ids[:2])).id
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
async def test_central_box_receipt_and_compensation(pg_session):
    """Four deliveries in a single manifest. Each has its own correction boundary."""
    db = pg_session
    origin, branch, _, central, author, worker, office, courier = await seed_locations(db)
    cards = [Card(service_year=2023, card_number=uuid4().hex, full_name="Синтетика ЦО",
                  date_of_birth=date(1990, 3, 5), origin_branch_id=origin.id,
                  current_location_id=branch.id, status="active") for _ in range(8)]
    db.add_all(cards)
    await db.flush()
    flow = PostgreSQLShipmentWorkflow(db)
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    boxes = [(await flow.create_box(location_id=branch.id, actor_id=author.id,
                                    card_ids=[c.id for c in cards[i:i+2]])).id for i in range(0, 8, 2)]
    draft = await flow.create_draft(from_location_id=branch.id, to_location_id=central.id,
                                    issued_by=author.id, courier_id=courier.id)
    sid = draft.id
    for box in boxes:
        await flow.add_box(shipment_id=sid, box_id=box, actor_id=author.id)
    await flow.hand_over(shipment_id=sid, actor_id=author.id)
    await boundary(db)

    async def manifest():
        return list((await db.execute(text("""
            SELECT box_id,card_id FROM shipment_cards WHERE shipment_id=:s ORDER BY box_id,card_id
        """), {"s":sid})).all())

    original = await manifest()
    assert len(original) == 8

    async def verify(box, transit):
        await boundary(db)
        assert original == await manifest()
        ids = {card for bid, card in original if bid == box}
        assert len(ids) == 2
        assert set(await db.scalars(text("""
            SELECT card_id FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL
        """), {"b":box})) == (ids if transit else set())
        assert await db.scalar(text("SELECT status FROM boxes WHERE id=:b"), {"b":box}) == (
            "active" if transit else "written_off")
        for model, objects in [(Card, list(ids)), (Box, [box])]:
            owners = await current_responsibilities(db, model, objects)
            assert all(owners[obj].subject_id == (courier.id if transit else central.id) for obj in objects)

    async def receipt(box):
        return await db.scalar(text("""
            SELECT max(id) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.box_received'
              AND payload->>'box_id'=:b
        """), {"s":sid, "b":str(box)})

    async def correct(box, event, actor=office.id, reason="wrong_box", key=None):
        await flow.correct_box_receipt(shipment_id=sid, box_id=box, actor_id=actor, original_event_id=event,
                                       reason_code=reason, command_id=key)

    first, external, packed, last = boxes
    params = dict(shipment_id=sid, actor_id=office.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.receive_box(shipment_id=sid, actor_id=worker.id, box_id=first, actual_count=2)
    for count, mismatch in [(1, False), (2, True)]:
        assert not (await flow.receive_box(**params, box_id=first, actual_count=count,
                                           composition_mismatch=mismatch))["accepted"]
        await verify(first, True)
        assert await receipt(first) is None
    # An aborted outer transaction must not consume the key or leave any partial state.
    key = uuid4()
    async with db.begin_nested() as sp:
        await flow.receive_box(**params, box_id=first, actual_count=2, command_id=key)
        await verify(first, False)
        await sp.rollback()
    assert await receipt(first) is None
    await verify(first, True)
    for _ in range(2):
        result = await flow.receive_box(**params, box_id=first, actual_count=2, command_id=key)
        assert result["accepted"] and result["auto_unpacked"]
        await verify(first, False)
    await verify(last, True)
    event = await receipt(first)
    for actor, reason in [(author.id, "wrong_box"), (worker.id, "wrong_box"), (office.id, "")]:
        with pytest.raises(ShipmentWorkflowError):
            await correct(first, event, actor, reason)
    await verify(first, False)
    correction_key = uuid4()
    for _ in range(2):
        await correct(first, event, key=correction_key)
        await verify(first, True)
    assert await db.scalar(text("""
        SELECT count(*) FROM domain_events undo JOIN domain_events original
          ON original.id=undo.correction_of_event_id
        WHERE original.event_type='box.auto_written_off' AND undo.event_type='box.auto_writeoff_reversed'
          AND undo.aggregate_id=:b AND original.payload->>'receipt_event_id'=:e
    """), {"b":first, "e":str(event)}) == 1
    assert (await flow.receive_box(**params, box_id=first, actual_count=2))["accepted"]
    await verify(first, False)
    events, _ = await history_page(db, office, "box", first, None)
    labels = [row["action"] for row in events]
    assert labels.count("Коробка автоматически списана при приёмке в ЦО") == 2
    assert labels.count("Автоматическое списание отменено, состав восстановлен") == 1
    for eid in (event, await receipt(first)):
        with pytest.raises(ShipmentWorkflowError):
            await correct(first, eid)
    assert await db.scalar(text("""
        SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NOT NULL
    """), {"b":first}) == 4
    for box in (external, packed):
        assert (await flow.receive_box(**params, box_id=box, actual_count=2))["accepted"]
        await verify(box, False)
    custody = PostgreSQLCardCustodyWorkflow(db)
    await custody.mark_external(actor_id=office.id, card_id=cards[2].id,
                                custody_status="at_court", organization="Суд UAT")
    with pytest.raises(ShipmentWorkflowError):
        await correct(external, await receipt(external))
    await custody.return_to_central_office(actor_id=office.id, card_id=cards[2].id)
    with pytest.raises(ShipmentWorkflowError):
        await correct(external, await receipt(external))
    await verify(external, False)
    await flow.create_box(actor_id=office.id, location_id=central.id, card_ids=[cards[5].id])
    with pytest.raises(ShipmentWorkflowError):
        await correct(packed, await receipt(packed))
    await verify(packed, False)
    assert (await flow.receive_box(**params, box_id=last, actual_count=2))["accepted"]
    await verify(last, False)
    assert await db.scalar(text("SELECT status FROM shipments WHERE id=:s"), {"s":sid}) == "received"
    await correct(last, await receipt(last))
    await verify(last, True)
    assert await db.scalar(text("SELECT status FROM shipments WHERE id=:s"), {"s":sid}) == "in_transit"
    await verify(first, False)
    assert (await flow.receive_box(**params, box_id=last, actual_count=2))["accepted"]
    await verify(last, False)
    manual = await flow.create_box(actor_id=office.id, location_id=central.id)
    await flow.write_off_box(actor_id=office.id, box_id=manual.id)
    await db.execute(text("RESET ROLE"))
    assert await db.scalar(text("SELECT count(*) FROM command_ledger WHERE command_id IN (:k,:c)"),
                           {"k":key, "c":correction_key}) == 2
    for box in (manual.id, first):
        async with db.begin_nested() as sp:
            with pytest.raises(DBAPIError, match="retired box"):
                await db.execute(text("UPDATE boxes SET status='active' WHERE id=:b"), {"b":box})
            await sp.rollback()
