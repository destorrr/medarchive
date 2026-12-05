"""Target grouped draft commands, exercised on the existing cutover rehearsal."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.adapters.postgresql.target_grouped_cutover import rehearse_grouped_request_constraints
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.adapters.postgresql.models import ArchiveShelf
from medarchive.services.postgresql_grouped_requests import GroupedRequestError, PostgreSQLGroupedRequests
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_grouped_draft_edit_and_submit(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    workflow = PostgreSQLGroupedRequests(pg_session)
    with pytest.raises(GroupedRequestError):
        await workflow.create_draft(actor_id=archivist.id, card_ids=ids)
    parent = await workflow.create_draft(actor_id=requester.id, card_ids=ids)
    with pytest.raises(GroupedRequestError):
        await workflow.create_draft(actor_id=requester.id, card_ids=ids)
    await workflow.edit_draft(request_id=parent, actor_id=requester.id, card_ids=ids[:1])
    await workflow.edit_draft(request_id=parent, actor_id=requester.id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester.id)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "submitted"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND reservation_active
    """), {"id": parent}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND status='removed_by_central_office'
    """), {"id": parent}) == 1
    with pytest.raises(GroupedRequestError):
        await workflow.edit_draft(request_id=parent, actor_id=requester.id, card_ids=ids[:1])


@pytest.mark.asyncio
async def test_grouped_start_processing_extracts_all_cards(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id, requester_id = archivist.id, requester.id
    box = await PostgreSQLShipmentWorkflow(pg_session).create_box(
        location_id=archive.id, actor_id=actor_id, card_ids=ids)
    shelf = ArchiveShelf(section_name="P09", shelf_name=uuid4().hex, is_active=True)
    pg_session.add(shelf)
    await pg_session.flush()
    await PostgreSQLArchiveWorkflow(pg_session).place_box(
        box_id=box.id, shelf_id=shelf.id, actor_id=actor_id)
    box_id = box.id
    workflow = PostgreSQLGroupedRequests(pg_session)
    parent = await workflow.create_draft(actor_id=requester_id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester_id)
    with pytest.raises(GroupedRequestError):
        await workflow.start_processing(request_id=parent, actor_id=requester_id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id
        AND status='extracted' AND reservation_active AND source_membership_id IS NOT NULL
    """), {"id": parent}) == 2
    assert not await pg_session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM box_cycles WHERE box_id=:box AND ended_at IS NULL)
        OR EXISTS (SELECT 1 FROM box_placements WHERE box_id=:box AND removed_at IS NULL)
    """), {"box": box_id})
    assert not await pg_session.scalar(text("SELECT EXISTS (SELECT 1 FROM shipments WHERE request_id=:id)"),
                                       {"id": parent})


@pytest.mark.asyncio
async def test_grouped_remove_restore_and_complete_without_shipment(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id = archivist.id
    box = await PostgreSQLShipmentWorkflow(pg_session).create_box(
        location_id=archive.id, actor_id=actor_id, card_ids=[])
    box_id = box.id
    workflow = PostgreSQLGroupedRequests(pg_session)
    parent = await workflow.create_draft(actor_id=requester.id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester.id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    items = list((await pg_session.scalars(text("""
        SELECT id FROM archive_request_items WHERE request_id=:id ORDER BY card_id
    """), {"id": parent})).all())
    args = {"request_id": parent, "actor_id": actor_id}
    with pytest.raises(GroupedRequestError, match="комментарий"):
        await workflow.remove_item(**args, item_id=items[0], target_box_id=box_id)
    await workflow.remove_item(**args, item_id=items[0], target_box_id=box_id, comment="Тест")
    assert await pg_session.scalar(text("""
        SELECT reservation_active FROM archive_request_items WHERE id=:item
    """), {"item": items[0]})
    await workflow.restore_item(**args, item_id=items[0], source_box_id=box_id)
    await workflow.remove_item(**args, item_id=items[0], target_box_id=box_id)
    await workflow.remove_item(**args, item_id=items[1], target_box_id=box_id, comment="Тест")
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    await workflow.complete_empty(**args)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "completed"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND reservation_active
    """), {"id": parent}) == 0
    assert not await pg_session.scalar(text("SELECT EXISTS (SELECT 1 FROM shipments WHERE request_id=:id)"),
                                       {"id": parent})


@pytest.mark.asyncio
async def test_grouped_fulfillment_draft_covers_all_extracted_items(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, courier = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(3)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id, courier_id = archivist.id, courier.id
    box = await PostgreSQLShipmentWorkflow(pg_session).create_box(
        location_id=archive.id, actor_id=actor_id, card_ids=[])
    workflow = PostgreSQLGroupedRequests(pg_session)
    parent = await workflow.create_draft(actor_id=requester.id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester.id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    excluded = await pg_session.scalar(text("""
        SELECT id FROM archive_request_items WHERE request_id=:id AND card_id=:card
    """), {"id": parent, "card": ids[0]})
    await workflow.remove_item(request_id=parent, item_id=excluded, actor_id=actor_id,
                               target_box_id=box.id, comment="Тест")
    args = {"request_id": parent, "actor_id": actor_id, "courier_id": courier_id}
    shipment = await workflow.create_fulfillment_draft(**args)
    with pytest.raises(GroupedRequestError):
        await workflow.create_fulfillment_draft(**args)
    with pytest.raises(GroupedRequestError):
        await workflow.restore_item(request_id=parent, item_id=excluded, actor_id=actor_id,
                                    source_box_id=box.id)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert set((await pg_session.scalars(text("""
        SELECT card_id FROM shipment_cards WHERE shipment_id=:shipment
    """), {"shipment": shipment})).all()) == set(ids[1:])
    assert await pg_session.scalar(text("SELECT status FROM shipments WHERE id=:id"),
                                   {"id": shipment}) == "draft"
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM cards WHERE id IN (
            SELECT card_id FROM shipment_cards WHERE shipment_id=:shipment
        ) AND current_location_id=:archive AND current_shipment_id IS NULL
    """), {"shipment": shipment, "archive": archive.id}) == 2


@pytest.mark.asyncio
async def test_grouped_handover_all_cards_after_courier_change(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, courier = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id, requester_id = archivist.id, requester.id
    workflow = PostgreSQLGroupedRequests(pg_session)
    parent = await workflow.create_draft(actor_id=requester_id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester_id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    shipment = await workflow.create_fulfillment_draft(
        request_id=parent, actor_id=actor_id, courier_id=courier.id)
    new_courier = await pg_session.scalar(text("""
        INSERT INTO couriers(full_name,is_active) VALUES ('Synthetic replacement',true) RETURNING id
    """))
    await workflow.change_fulfillment_courier(
        shipment_id=shipment, actor_id=actor_id, courier_id=new_courier)
    await pg_session.execute(text("UPDATE couriers SET is_active=false WHERE id=:id"), {"id": new_courier})
    await workflow.handover(shipment_id=shipment, actor_id=actor_id)
    with pytest.raises(GroupedRequestError):
        await workflow.handover(shipment_id=shipment, actor_id=actor_id)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM cards WHERE current_shipment_id=:shipment
    """), {"shipment": shipment}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id
        AND status='issued_pending_receipt' AND reservation_active
    """), {"id": parent}) == 2
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    assert await pg_session.scalar(text("""
        SELECT courier_name FROM grouped_fulfillment_courier_snapshot WHERE shipment_id=:shipment
    """), {"shipment": shipment}) == "Synthetic replacement"


@pytest.mark.asyncio
async def test_grouped_partial_and_bulk_receipt(pg_session):
    from medarchive.services.postgresql_responsibility import current_responsibilities
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, central, _, archivist, requester, courier = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(3)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id, requester_id, central_id = archivist.id, requester.id, central.id
    workflow = PostgreSQLGroupedRequests(pg_session)
    parent = await workflow.create_draft(actor_id=requester_id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester_id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    shipment = await workflow.create_fulfillment_draft(
        request_id=parent, actor_id=actor_id, courier_id=courier.id)
    before = await current_responsibilities(pg_session, Card, ids)
    assert all((r.subject_kind, r.subject_id) == ("location", archive.id) for r in before.values())
    await workflow.handover(shipment_id=shipment, actor_id=actor_id)
    transit = await current_responsibilities(pg_session, Card, ids)
    assert all((r.subject_kind, r.subject_id) == ("courier", courier.id) for r in transit.values())
    items = list((await pg_session.scalars(text("""
        SELECT id FROM archive_request_items WHERE request_id=:id ORDER BY card_id
    """), {"id": parent})).all())
    args = {"shipment_id": shipment, "actor_id": requester_id}
    with pytest.raises(GroupedRequestError):
        await workflow.confirm_bulk_receipt(**args, item_ids=[items[0], uuid4()])
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM shipment_cards WHERE shipment_id=:shipment AND received_at IS NOT NULL
    """), {"shipment": shipment}) == 0
    await workflow.confirm_item_receipt(**args, item_id=items[0])
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await connection.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    assert await pg_session.scalar(text("SELECT status FROM shipments WHERE id=:id"),
                                   {"id": shipment}) == "partially_received"
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND reservation_active
    """), {"id": parent}) == 3
    partial = await current_responsibilities(pg_session, Card, ids)
    assert sum(r.subject_kind == "location" and r.subject_id == central_id for r in partial.values()) == 1
    assert sum(r.subject_kind == "courier" and r.subject_id == courier.id for r in partial.values()) == 2
    await workflow.confirm_bulk_receipt(**args, item_ids=items[1:])
    final = await current_responsibilities(pg_session, Card, ids)
    assert all((r.subject_kind, r.subject_id) == ("location", central_id) for r in final.values())
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM shipments WHERE id=:id"),
                                   {"id": shipment}) == "received"
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "completed"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND reservation_active
    """), {"id": parent}) == 0
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM cards WHERE current_location_id=:central AND id IN (
            SELECT card_id FROM shipment_cards WHERE shipment_id=:shipment
        ) AND current_shipment_id IS NULL
    """), {"central": central_id, "shipment": shipment}) == 3


@pytest.mark.asyncio
async def test_grouped_not_found_without_reason(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id, requester_id, archive_id = archivist.id, requester.id, archive.id
    workflow = PostgreSQLGroupedRequests(pg_session)
    parent = await workflow.create_draft(actor_id=requester_id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester_id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    items = list((await pg_session.scalars(text("""
        SELECT id FROM archive_request_items WHERE request_id=:id ORDER BY card_id
    """), {"id": parent})).all())
    args = {"request_id": parent, "actor_id": actor_id}
    await workflow.mark_not_found(**args, item_id=items[0])
    assert await pg_session.scalar(text("""
        SELECT reservation_active FROM archive_request_items WHERE id=:item
    """), {"item": items[0]})
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    await workflow.mark_not_found(**args, item_id=items[1], comment="  Тест  ")
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "processing"
    await workflow.complete_empty(**args)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "completed"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id
        AND status='not_found' AND NOT reservation_active
    """), {"id": parent}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM cards c JOIN archive_request_items i ON i.card_id=c.id
        WHERE i.request_id=:id AND c.status='active' AND c.current_location_id=:archive
        AND c.current_shipment_id IS NULL
    """), {"id": parent, "archive": archive_id}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM domain_events WHERE aggregate_id=:id
        AND event_type='archive_request.item_marked_not_found' AND NOT (payload ? 'reason_code')
    """), {"id": parent}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM domain_events WHERE aggregate_id=:id
        AND event_type='archive_request.item_marked_not_found' AND payload->>'comment'='Тест'
    """), {"id": parent}) == 1


@pytest.mark.asyncio
async def test_grouped_cancel_returns_cards_and_cancels_draft(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, courier = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    actor_id, requester_id = archivist.id, requester.id
    box = await PostgreSQLShipmentWorkflow(pg_session).create_box(
        location_id=archive.id, actor_id=actor_id, card_ids=ids)
    box_id = box.id
    workflow = PostgreSQLGroupedRequests(pg_session)
    draft = await workflow.create_draft(actor_id=requester_id, card_ids=ids)
    await workflow.cancel(request_id=draft, actor_id=requester_id)
    parent = await workflow.create_draft(actor_id=requester_id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester_id)
    await workflow.start_processing(request_id=parent, actor_id=actor_id)
    shipment = await workflow.create_fulfillment_draft(
        request_id=parent, actor_id=actor_id, courier_id=courier.id)
    with pytest.raises(GroupedRequestError):
        await workflow.cancel(request_id=parent, actor_id=actor_id)
    await workflow.cancel(request_id=parent, actor_id=actor_id, reason="Тест")
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "cancelled"
    assert await pg_session.scalar(text("SELECT status FROM shipments WHERE id=:id"),
                                   {"id": shipment}) == "cancelled"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id
        AND status='cancelled' AND NOT reservation_active AND returned_membership_id IS NOT NULL
    """), {"id": parent}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM box_card_memberships m JOIN box_cycles bc ON bc.id=m.box_cycle_id
        WHERE bc.box_id=:box AND m.removed_at IS NULL AND bc.ended_at IS NULL
    """), {"box": box_id}) == 2


@pytest.mark.asyncio
async def test_grouped_reservation_blocks_ordinary_box_changes(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex, full_name="Synthetic patient",
                date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                current_location_id=archive.id, status="active")
    pg_session.add(card)
    await pg_session.flush()
    card_id, actor_id, requester_id = card.id, archivist.id, requester.id
    shipping = PostgreSQLShipmentWorkflow(pg_session)
    source = await shipping.create_box(location_id=archive.id, actor_id=actor_id,
                                       card_ids=[card_id])
    target = await shipping.create_box(location_id=archive.id, actor_id=actor_id)
    source_id, target_id = source.id, target.id
    grouped = PostgreSQLGroupedRequests(pg_session)
    parent = await grouped.create_draft(actor_id=requester_id, card_ids=[card_id])
    with pytest.raises(ValueError, match="незавершённая заявка"):
        await shipping.remove_card_from_box(box_id=source_id, card_id=card_id, actor_id=actor_id)
    with pytest.raises(ValueError, match="незавершённая заявка"):
        await shipping.repack_archive_cards(source_box_id=source_id, target_box_id=target_id,
                                            card_ids=[card_id], actor_id=actor_id)
    await grouped.cancel(request_id=parent, actor_id=requester_id)
    await shipping.repack_archive_cards(source_box_id=source_id, target_box_id=target_id,
                                        card_ids=[card_id], actor_id=actor_id)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
