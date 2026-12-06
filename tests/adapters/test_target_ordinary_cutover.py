"""Exercise individual ordinary box receipt with actual coupled DDL."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from medarchive.adapters.postgresql.models import Card, DomainEvent
from medarchive.adapters.postgresql.receipt_correction import project_effective_box_receipt
from medarchive.adapters.postgresql.target_ordinary_cutover import rehearse_ordinary_manifest_constraints
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
@pytest.mark.parametrize("discrepancy", [None, "missing_box", "extra_box", "correction"])
async def test_ordinary_individual_receipt_rehearsal(pg_session, discrepancy):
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
    if discrepancy in ("missing_box", "extra_box"):
        before = (await c.execute(text("""
            SELECT box_id,received_at FROM public.shipment_boxes WHERE shipment_id=:sid ORDER BY box_id
        """),p)).all()
        # An expected box cannot be recorded as extra, and a missing box
        # needs an identity in the outstanding manifest.
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.execute(text("""
                    INSERT INTO public.shipment_discrepancies
                        (shipment_id,kind,recorded_by,observed_box_id)
                    VALUES (:sid,'extra_box',:actor,:box)
                """),{**p,"box":boxes[0].id})
        assert error.value.orig.sqlstate == "23514"
        extra = None
        if discrepancy == "extra_box":
            with pytest.raises(DBAPIError) as error:
                async with c.begin_nested():
                    await c.execute(text("INSERT INTO public.shipment_discrepancies (shipment_id,kind,recorded_by) VALUES (:sid,'extra_box',:actor)"),p)
            assert error.value.orig.sqlstate == "23514"
            extra = (await workflow.create_box(location_id=origin.id, actor_id=sender.id)).id
        await c.execute(text("""
            INSERT INTO public.shipment_discrepancies
                (shipment_id,kind,recorded_by,expected_box_id,observed_box_id)
            VALUES (:sid,:kind,:actor,:expected,:observed)
        """),{**p,"kind":discrepancy,"expected":boxes[1].id if discrepancy=="missing_box" else None,"observed":extra})
        assert before == (await c.execute(text("""
            SELECT box_id,received_at FROM public.shipment_boxes WHERE shipment_id=:sid ORDER BY box_id
        """),p)).all()
        assert await c.scalar(text("SELECT count(*) FROM public.boxes WHERE current_shipment_id=:sid"),p)==2
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.execute(text("DELETE FROM public.shipment_discrepancies WHERE shipment_id=:sid"),p)
        assert error.value.orig.sqlstate == "23514"
    history_query = text("""
        SELECT * FROM public.shipment_discrepancies WHERE shipment_id=:sid ORDER BY id
    """)
    history = (await c.execute(history_query,p)).all()
    for index, (box, card) in enumerate(zip(boxes, cards)):
        await c.execute(text("""
            UPDATE public.shipment_boxes SET received_at=clock_timestamp(), received_by=:actor
            WHERE shipment_id=:sid AND box_id=:id
        """), {**p, "id": box.id})
        for table, obj in (("boxes", box), ("cards", card)):
            await c.execute(text(f"UPDATE public.{table} SET current_location_id=:destination, current_shipment_id=NULL WHERE id=:id"),
                            {**p, "id": obj.id})
        if index == 1:
            close = text("""
                UPDATE public.shipments SET status='received',received_at=now(),received_by=:actor
                WHERE id=:sid
            """)
            if discrepancy == "extra_box":
                with pytest.raises(DBAPIError) as error:
                    async with c.begin_nested():
                        await c.execute(close,p)
                assert error.value.orig.sqlstate == "23514"
                assert "unresolved discrepancies" in str(error.value.orig)
                assert await c.scalar(text("SELECT status FROM public.shipments WHERE id=:sid"),p)=="in_transit"
                await c.execute(text("""INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    SELECT 'shipment.discrepancy_resolved','shipment',:sid,:actor,jsonb_build_object('discrepancy_id',id)
                    FROM public.shipment_discrepancies WHERE shipment_id=:sid"""),p)
                await c.execute(close,p)
            elif discrepancy != "correction":
                await c.execute(close,p)
        await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert await c.scalar(text("SELECT count(*) FROM public.boxes WHERE current_shipment_id=:sid"), p) == 1-index
        assert await c.scalar(text("SELECT count(*) FROM public.cards WHERE current_shipment_id=:sid"), p) == 1-index
        await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
        if index == 0 and discrepancy == "missing_box":
            with pytest.raises(DBAPIError) as error:
                async with c.begin_nested():
                    await c.execute(text("""
                        UPDATE public.shipments SET status='received',
                            received_at=clock_timestamp(),received_by=:actor WHERE id=:sid
                    """),p)
            assert error.value.orig.sqlstate == "23514"
            assert "unresolved discrepancies" in str(error.value.orig)
    assert await c.scalar(text("SELECT count(*) FROM public.shipment_cards WHERE shipment_id=:sid"), p) == 0
    if discrepancy == "correction":
        # Persist actual receipt and correction events for the same box.
        q = {**p, "box": boxes[0].id}
        received_at = await c.scalar(text("""
            SELECT received_at FROM public.shipment_boxes
            WHERE shipment_id=:sid AND box_id=:box
        """), q)
        original = DomainEvent(
            event_type="shipment.box_received", aggregate_type="shipment",
            aggregate_id=shipment.id, actor_user_id=archivist.id,
            occurred_at=received_at,
            payload={"version":1,"shipment_id":str(shipment.id),"box_id":str(boxes[0].id)},
        )
        pg_session.add(original)
        await pg_session.flush()
        correction = DomainEvent(
            event_type="shipment.box_receipt_corrected", aggregate_type="shipment",
            aggregate_id=shipment.id, actor_user_id=archivist.id,
            occurred_at=await c.scalar(text("SELECT clock_timestamp()")),
            correction_of_event_id=original.id,
            payload={**original.payload,"original_event_id":original.id,"reason_code":"test_reason"},
        )
        pg_session.add(correction)
        await pg_session.flush()
        q.update(receipt=original.id, correction=correction.id)
        insert = text("""
            INSERT INTO public.box_receipt_invalidations
                (receipt_event_id,correction_event_id,shipment_id,box_id,invalidated_by)
            VALUES (:receipt,:correction,:sid,:box,:actor)
        """)
        # Wrong manifest box must fail, even though it belongs to the shipment.
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.execute(insert,{**q,"box":boxes[1].id})
        assert error.value.orig.sqlstate == "23514"
        before = (await c.execute(text("""
            SELECT * FROM public.shipment_boxes WHERE shipment_id=:sid ORDER BY box_id
        """),q)).all()
        box_before = (await c.execute(text("SELECT * FROM public.boxes WHERE id=:box"),q)).one()
        await c.execute(insert,q)
        ids = frozenset((await c.execute(text("""
            SELECT receipt_event_id FROM public.box_receipt_invalidations
            WHERE shipment_id=:sid AND box_id=:box
        """),q)).scalars())
        assert ids == frozenset({original.id})
        assert project_effective_box_receipt(
            shipment.id, boxes[0].id, [original], [correction],
            explicitly_invalidated_receipt_ids=ids,
        ) is None
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.execute(insert,q)
        assert error.value.orig.sqlstate == "23505"
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.execute(text("""
                    DELETE FROM public.box_receipt_invalidations WHERE receipt_event_id=:receipt
                """),q)
        assert error.value.orig.sqlstate == "23514"
        assert before == (await c.execute(text("""
            SELECT * FROM public.shipment_boxes WHERE shipment_id=:sid ORDER BY box_id
        """),q)).all()
        assert box_before == (await c.execute(text("SELECT * FROM public.boxes WHERE id=:box"),q)).one()
        effective_sql = text("SELECT public.medarchive_rehearsal_effective_box_receipt(:sid,:box)")
        assert await c.scalar(effective_sql,q) is None
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.execute(text("""
                    UPDATE public.shipments SET status='received',
                        received_at=clock_timestamp(),received_by=:actor WHERE id=:sid
                """),q)
        assert error.value.orig.sqlstate == "23514"
        assert "effective box receipts" in str(error.value.orig)
        # Synthetic repeat evidence: the box is already at the archive in
        # this fixture. No movement or placement is authorized by the event.
        repeat = DomainEvent(
            event_type="shipment.box_received",aggregate_type="shipment",
            aggregate_id=shipment.id,actor_user_id=archivist.id,
            occurred_at=await c.scalar(text("SELECT clock_timestamp()")),
            payload=dict(original.payload),
        )
        pg_session.add(repeat)
        await pg_session.flush()
        assert await c.scalar(effective_sql,q)==repeat.occurred_at
        assert project_effective_box_receipt(
            shipment.id,boxes[0].id,[original,repeat],[correction],
            explicitly_invalidated_receipt_ids=ids,
        ).receipt_event_id==repeat.id
        await c.execute(text("""
            UPDATE public.shipments SET status='received',
                received_at=clock_timestamp(),received_by=:actor WHERE id=:sid
        """),q)
        await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert before == (await c.execute(text("""
            SELECT * FROM public.shipment_boxes WHERE shipment_id=:sid ORDER BY box_id
        """),q)).all()

    assert history == (await c.execute(history_query,p)).all()
    assert await c.scalar(text("SELECT status FROM public.shipments WHERE id=:sid"),p) == (
        "received"
    )


@pytest.mark.asyncio
async def test_ordinary_target_service_handover_and_receipt(pg_session):
    c = await pg_session.connection()
    await rehearse_ordinary_manifest_constraints(c)
    branch, origin, archive, _, sender, archivist, _, courier = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex, full_name="Synthetic patient",
                date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                current_location_id=origin.id, status="active")
    pg_session.add(card)
    await pg_session.flush()
    workflow = PostgreSQLShipmentWorkflow(pg_session)
    box = await workflow.create_box(location_id=origin.id, actor_id=sender.id,
                                    card_ids=[card.id])
    shipment = await workflow.create_draft(from_location_id=origin.id,
        to_location_id=archive.id, courier_id=courier.id, issued_by=sender.id)
    await workflow.add_box(shipment_id=shipment.id, box_id=box.id, actor_id=sender.id)
    await workflow.hand_over(shipment_id=shipment.id, actor_id=sender.id)
    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    assert await c.scalar(text("SELECT count(*) FROM shipment_cards WHERE shipment_id=:id"),
                          {"id": shipment.id}) == 0
    from medarchive.services.postgresql_manifest import manifest_cards
    assert [(bid, obj.id) for bid, obj in await manifest_cards(pg_session, shipment)] == [(box.id, card.id)]
    await workflow.receive_box(shipment_id=shipment.id, box_id=box.id, actor_id=archivist.id)
    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert [(bid, obj.id) for bid, obj in await manifest_cards(pg_session, shipment)] == [(box.id, card.id)]
    assert shipment.status == "received"
    assert card.current_location_id == archive.id
    assert card.current_shipment_id is None
    assert box.current_location_id == archive.id
