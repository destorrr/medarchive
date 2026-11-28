"""Exercise individual ordinary box receipt with actual coupled DDL."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.adapters.postgresql.target_ordinary_cutover import rehearse_ordinary_manifest_constraints
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_ordinary_individual_receipt_rehearsal(pg_session):
    c = await pg_session.connection()
    await rehearse_ordinary_manifest_constraints(c)
    branch, origin, archive, _, sender, archivist, _, courier = await seed_locations(pg_session)
    workflow = PostgreSQLShipmentWorkflow(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=origin.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    boxes = []
    for card in cards:
        box = await workflow.create_box(location_id=origin.id, actor_id=sender.id)
        await workflow.add_card_to_box(box_id=box.id, card_id=card.id, actor_id=sender.id)
        boxes.append(box)
    shipment = await workflow.create_draft(
        from_location_id=origin.id, to_location_id=archive.id,
        courier_id=courier.id, issued_by=sender.id,
    )
    for box in boxes:
        await workflow.add_box(shipment_id=shipment.id, box_id=box.id, actor_id=sender.id)
    p = {"sid": shipment.id, "destination": archive.id, "actor": archivist.id}
    # Legacy add_box may populate redundant card rows; remove them in draft.
    await c.execute(text("DELETE FROM public.shipment_cards WHERE shipment_id=:sid"), p)
    await c.execute(text("UPDATE public.shipments SET status='in_transit', handed_over_at=now() WHERE id=:sid"), p)
    for table, objects in (("boxes", boxes), ("cards", cards)):
        for obj in objects:
            await c.execute(text(f"UPDATE public.{table} SET current_location_id=NULL, current_shipment_id=:sid WHERE id=:id"),
                            {**p, "id": obj.id})
    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    for index, (box, card) in enumerate(zip(boxes, cards)):
        await c.execute(text("""
            UPDATE public.shipment_boxes SET received_at=now(), received_by=:actor
            WHERE shipment_id=:sid AND box_id=:id
        """), {**p, "id": box.id})
        for table, obj in (("boxes", box), ("cards", card)):
            await c.execute(text(f"UPDATE public.{table} SET current_location_id=:destination, current_shipment_id=NULL WHERE id=:id"),
                            {**p, "id": obj.id})
        if index == 1:
            await c.execute(text("""
                UPDATE public.shipments SET status='received',received_at=now(),received_by=:actor
                WHERE id=:sid
            """), p)
        await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert await c.scalar(text("SELECT count(*) FROM public.boxes WHERE current_shipment_id=:sid"), p) == 1-index
        assert await c.scalar(text("SELECT count(*) FROM public.cards WHERE current_shipment_id=:sid"), p) == 1-index
        await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    assert await c.scalar(text("SELECT count(*) FROM public.shipment_cards WHERE shipment_id=:sid"), p) == 0
