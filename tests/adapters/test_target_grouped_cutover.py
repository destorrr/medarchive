"""Grouped P09 rehearsal: one manifest, two individual receipts."""
from datetime import date
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from medarchive.adapters.postgresql.models import Card
from medarchive.adapters.postgresql.target_grouped_cutover import rehearse_grouped_request_constraints
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_grouped_p09_partial_receipt(pg_session):
    c = await pg_session.connection()
    await rehearse_grouped_request_constraints(c)
    branch, _, archive, central, _, archivist, requester, courier = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980,1,1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    p = {"requester": requester.id, "archivist": archivist.id, "archive": archive.id,
         "central": central.id, "courier": courier.id}
    p["parent"] = await c.scalar(text("""
        INSERT INTO public.archive_requests(requested_by) VALUES (:requester) RETURNING id
    """), p)
    items = []
    for card in cards:
        items.append(await c.scalar(text("""
            INSERT INTO public.archive_request_items
                (request_id,card_id,status,reservation_active,added_at,added_by)
            VALUES (:parent,:card,'pending',true,now(),:requester) RETURNING id
        """), {**p,"card":card.id}))
    async def boundary():
        await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    await boundary()
    await c.execute(text("UPDATE public.archive_requests SET status='submitted' WHERE id=:parent"),p)
    await boundary()
    await c.execute(text("UPDATE public.archive_requests SET status='processing' WHERE id=:parent"),p)
    await c.execute(text("""
        UPDATE public.archive_request_items SET status='extracted',extracted_at=now(),
            extracted_by=:archivist WHERE request_id=:parent
    """),p)
    p["sid"] = await c.scalar(text("""
        INSERT INTO public.shipments(from_location_id,to_location_id,courier_id,issued_by,request_id)
        VALUES (:archive,:central,:courier,:archivist,:parent) RETURNING id
    """),p)
    for card,item in zip(cards,items):
        await c.execute(text("""
            INSERT INTO public.shipment_cards(shipment_id,card_id,request_item_id)
            VALUES (:sid,:card,:item)
        """),{**p,"card":card.id,"item":item})
    await boundary()
    await c.execute(text("UPDATE public.shipments SET status='in_transit',handed_over_at=now() WHERE id=:sid"),p)
    await c.execute(text("""
        UPDATE public.archive_request_items SET status='issued_pending_receipt' WHERE request_id=:parent
    """),p)
    for card in cards:
        await c.execute(text("""
            UPDATE public.cards SET current_location_id=NULL,current_shipment_id=:sid WHERE id=:card
        """),{**p,"card":card.id})
    await boundary()
    for index,(card,item) in enumerate(zip(cards,items)):
        q={**p,"card":card.id,"item":item}
        await c.execute(text("""
            UPDATE public.shipment_cards SET received_at=now(),received_by=:requester
            WHERE shipment_id=:sid AND card_id=:card
        """),q)
        await c.execute(text("""
            UPDATE public.cards SET current_location_id=:central,current_shipment_id=NULL WHERE id=:card
        """),q)
        await c.execute(text("UPDATE public.archive_request_items SET status='completed' WHERE id=:item"),q)
        if index==0:
            await c.execute(text("UPDATE public.shipments SET status='partially_received' WHERE id=:sid"),p)
        else:
            await c.execute(text("""
                UPDATE public.shipments SET status='received',received_at=now(),received_by=:requester WHERE id=:sid
            """),p)
            await c.execute(text("UPDATE public.archive_requests SET status='completed' WHERE id=:parent"),p)
            await c.execute(text("UPDATE public.archive_request_items SET reservation_active=false WHERE request_id=:parent"),p)
        await boundary()
        assert await c.scalar(text("""
            SELECT count(*) FROM public.archive_request_items WHERE request_id=:parent AND reservation_active
        """),p)==(2 if index==0 else 0)
        assert await c.scalar(text("SELECT count(*) FROM public.cards WHERE current_shipment_id=:sid"),p)==1-index


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["not_found", "cancelled", "completed_without_shipment"])
async def test_grouped_p09_without_fulfillment(pg_session, outcome):
    c = await pg_session.connection()
    await rehearse_grouped_request_constraints(c)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex, full_name="Synthetic patient",
                date_of_birth=date(1980,1,1), origin_branch_id=branch.id,
                current_location_id=archive.id, status="active")
    pg_session.add(card)
    await pg_session.flush()
    p = {"requester":requester.id,"card":card.id,"actor":archivist.id}
    p["parent"] = await c.scalar(text("""
        INSERT INTO public.archive_requests(requested_by) VALUES (:requester) RETURNING id
    """),p)
    await c.execute(text("""
        INSERT INTO public.archive_request_items
            (request_id,card_id,status,reservation_active,added_at,added_by)
        VALUES (:parent,:card,'pending',true,now(),:requester)
    """),p)
    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    await c.execute(text("UPDATE public.archive_requests SET status='submitted' WHERE id=:parent"),p)
    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    if outcome == "cancelled":
        await c.execute(text("UPDATE public.archive_requests SET status='cancelled' WHERE id=:parent"),p)
        await c.execute(text("""
            UPDATE public.archive_request_items SET status='cancelled',reservation_active=false
            WHERE request_id=:parent
        """),p)
    else:
        await c.execute(text("UPDATE public.archive_requests SET status='processing' WHERE id=:parent"),p)
        await c.execute(text("""
            UPDATE public.archive_request_items SET status='not_found',resolved_at=now(),resolved_by=:actor
            WHERE request_id=:parent
        """),p)
        await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await c.execute(text("SET CONSTRAINTS ALL DEFERRED"))
        if outcome == "completed_without_shipment":
            with pytest.raises(DBAPIError) as error:
                async with c.begin_nested():
                    await c.execute(text("UPDATE public.archive_requests SET status='completed' WHERE id=:parent"),p)
                    await c.execute(text("""
                        UPDATE public.archive_request_items SET status='completed',reservation_active=false
                        WHERE request_id=:parent
                    """),p)
                    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            assert error.value.orig.sqlstate == "23514"
            assert await c.scalar(text("SELECT status FROM public.archive_requests WHERE id=:parent"),p)=="processing"
            return
        await c.execute(text("UPDATE public.archive_requests SET status='completed' WHERE id=:parent"),p)
        await c.execute(text("""
            UPDATE public.archive_request_items SET reservation_active=false WHERE request_id=:parent
        """),p)
    await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await c.scalar(text("""
        SELECT count(*) FROM public.archive_request_items WHERE request_id=:parent AND reservation_active
    """),p)==0
    assert await c.scalar(text("SELECT count(*) FROM public.shipments WHERE request_id=:parent"),p)==0
