"""0069: exercise final ACL and deferred invariants at each physical boundary."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from medarchive.adapters.postgresql.models import Box, Branch, Card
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
    cards = [Card(service_year=2023, card_number=uuid4().hex, full_name="Synthetic test",
                  date_of_birth=date(1990, 3, 5), origin_branch_id=org.id,
                  current_location_id=archive.id, status="active") for org in (origin, origin, other)]
    db.add_all(cards)
    await db.flush()
    ids = [card.id for card in cards]
    flow = PostgreSQLShipmentWorkflow(db)
    requests = PostgreSQLGroupedRequests(db)
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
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
    bid = (await flow.create_box(location_id=archive.id, actor_id=worker.id)).id
    positions = (await db.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:p"),
                                  {"p": parent})).all()
    mapping = dict.fromkeys(positions, bid)
    with pytest.raises(GroupedRequestError):
        await requests.create_fulfillment_draft(**args, courier_id=courier.id, boxes_by_item=mapping)
    await requests.start_processing(**args)
    for invalid in [{positions[0]: bid}, {**mapping, uuid4(): bid}, {**mapping, positions[1]: uuid4()}]:
        with pytest.raises(GroupedRequestError):
            await requests.create_fulfillment_draft(**args, courier_id=courier.id, boxes_by_item=invalid)
    assert not await db.scalar(text("SELECT EXISTS(SELECT FROM box_card_memberships WHERE box_id=:b)"), {"b": bid})
    sid = await requests.create_fulfillment_draft(**args, courier_id=courier.id, boxes_by_item=mapping)
    await boundary(db)
    await requests.handover(shipment_id=sid, actor_id=worker.id)
    await boundary(db)

    async def responsible(subject):
        for model, objects in [(Box, [bid]), (Card, ids[:2])]:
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
        :a,'receive',NULL,:s,NULL,'{}',gen_random_uuid(),gen_random_uuid())->>'result_code'"""),
        dict(a=author.id, s=sid)) != "success"
    async with db.begin_nested() as sp:
        with pytest.raises(DBAPIError):
            await db.execute(text("DELETE FROM shipment_cards WHERE shipment_id=:s"), {"s": sid})
        await sp.rollback()
    with pytest.raises(ShipmentWorkflowError):
        await flow.receive_box(shipment_id=sid, box_id=bid, actor_id=office.id, actual_count=2)
    async def totals(route):
        series = await movement_series(db, route=route)
        return [s["total"] for s in series] + [series[0]["mismatches"], series[0]["corrections"]]

    baseline = await totals("archive_branch")

    async def check_receipt(accepted, mismatches, corrections):
        current = await totals("archive_branch")
        assert [x-y for x, y in zip(current, baseline)] == [accepted, 0, accepted*2, mismatches, corrections]

    receipt = dict(shipment_id=sid, box_id=bid, actor_id=author.id)
    key = uuid4()
    for _ in range(2):
        result = await flow.receive_box(**receipt, actual_count=1, command_id=key)
        assert not result["accepted"] and result["expected"] == 2
    with pytest.raises(ShipmentWorkflowError):
        await flow.receive_box(**receipt, actual_count=2, command_id=key)
    assert not (await flow.receive_box(**receipt, actual_count=2, composition_mismatch=True))["accepted"]
    await responsible(courier)
    await parent_status("processing", 2)
    assert (await flow.receive_box(**receipt, actual_count=2))["accepted"]
    await boundary(db)
    await parent_status("completed", 0)
    await responsible(branch)
    await check_receipt(1, 2, 0)
    original = await db.scalar(text("""
        SELECT id FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.box_received'
    """), {"s": sid})
    await flow.correct_box_receipt(**receipt, original_event_id=original, reason_code="wrong_box")
    await boundary(db)
    await responsible(courier)
    await parent_status("processing", 2)
    await check_receipt(0, 2, 1)
    assert not (await flow.receive_box(**receipt, actual_count=3))["accepted"]
    assert (await flow.receive_box(**receipt, actual_count=2))["accepted"]
    await boundary(db)
    await parent_status("completed", 0)
    await responsible(branch)
    assert await db.scalar(text("""
        SELECT count(*) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.box_counted'
    """), {"s": sid}) == 5
    for source, target, actor, receiver in [(branch, central, author, office), (central, archive, office, worker)]:
        route = "branch_co" if source == branch else "co_to_archive"
        before = await totals(route)
        draft = await flow.create_draft(from_location_id=source.id, to_location_id=target.id,
                                        issued_by=actor.id, courier_id=courier.id)
        await flow.add_box(shipment_id=draft.id, box_id=bid, actor_id=actor.id)
        await flow.hand_over(shipment_id=draft.id, actor_id=actor.id)
        await boundary(db)
        await responsible(courier)
        assert (await flow.receive_box(shipment_id=draft.id, box_id=bid, actor_id=receiver.id,
                                       actual_count=2))["accepted"]
        await boundary(db)
        await responsible(target)
        assert [x-y for x, y in zip(await totals(route), before)] == [1, 2, 2, 0, 0]
        await parent_status("completed", 0)
    await check_receipt(1, 3, 1)
    latest = await db.scalar(text("""
        SELECT max(id) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.box_received'
    """), {"s": sid})
    with pytest.raises(ShipmentWorkflowError):
        await flow.correct_box_receipt(**receipt, original_event_id=latest, reason_code="wrong_box")
    await parent_status("completed", 0)
    await responsible(archive)
    await db.execute(text("RESET ROLE"))
    async with db.begin_nested() as sp:
        with pytest.raises(DBAPIError):
            await db.execute(text("DELETE FROM shipment_cards WHERE shipment_id=:s"), {"s": sid})
        await sp.rollback()
