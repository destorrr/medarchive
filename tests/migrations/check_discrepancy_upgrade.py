"""Upgrade retained ordinary shipments from 0063 and verify receipt."""
import asyncio
import os
import subprocess
from datetime import date
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import seed_locations

URL = os.environ["MEDARCHIVE_DATABASE_URL"]
SIG = "public.medarchive_rehearsal_discrepancy()"

async def seed():
    engine = create_async_engine(URL)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            branch, origin, archive, _, sender, archivist, _, courier = await seed_locations(session)
            workflow = PostgreSQLShipmentWorkflow(session)
            # Restore the historical 0063 trigger body for this disposable fixture.
            # The shared rehearsal source now installs the corrected definition.
            definition = await session.scalar(text("SELECT pg_get_functiondef(CAST(:sig AS regprocedure))"), {"sig": SIG})
            old = "NEW.expected_box_id IS NOT NULL OR NEW.observed_box_id IS NULL OR EXISTS ("
            assert definition.count(old) == 1
            await session.execute(text(definition.replace(old, "NEW.expected_box_id IS NOT NULL OR EXISTS (")))
            cases = []
            for _ in range(2):
                card = Card(card_number=uuid4().hex, full_name="Synthetic receipt patient", date_of_birth=date(1980,1,1),
                            origin_branch_id=branch.id, current_location_id=origin.id, status="active")
                session.add(card)
                await session.flush()
                box = await workflow.create_box(location_id=origin.id, actor_id=sender.id, card_ids=[card.id])
                shipment = await workflow.create_draft(from_location_id=origin.id, to_location_id=archive.id, courier_id=courier.id, issued_by=sender.id)
                await workflow.add_box(shipment_id=shipment.id, box_id=box.id, actor_id=sender.id)
                await workflow.hand_over(shipment_id=shipment.id, actor_id=sender.id)
                for kind, expected in (("extra_box", None), ("missing_box", box.id)):
                    did = await session.scalar(text("""INSERT INTO shipment_discrepancies(shipment_id,kind,expected_box_id,recorded_by)
                        VALUES (:sid,:kind,:expected,:actor) RETURNING id"""), {"sid":shipment.id,"kind":kind,"expected":expected,"actor":archivist.id})
                    await workflow.resolve_box_discrepancy(shipment_id=shipment.id, discrepancy_id=did, actor_id=archivist.id)
                cases.append((shipment.id,box.id,archivist.id))
            await session.commit()
            return cases
    finally:
        await engine.dispose()

async def verify(cases):
    engine = create_async_engine(URL)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            workflow = PostgreSQLShipmentWorkflow(session)
            for index,(sid,bid,actor) in enumerate(cases):
                p={"sid":sid}
                before=(await session.execute(text("SELECT * FROM shipment_discrepancies WHERE shipment_id=:sid ORDER BY id"),p)).all()
                assert len(before)==2
                assert await session.scalar(text("SELECT status FROM shipments WHERE id=:sid"),p)=="in_transit"
                if index:
                    await workflow.receive(shipment_id=sid,actor_id=actor)
                else:
                    await workflow.receive_box(shipment_id=sid,box_id=bid,actor_id=actor)
                assert await session.scalar(text("SELECT status FROM shipments WHERE id=:sid"),p)=="received"
                assert before==(await session.execute(text("SELECT * FROM shipment_discrepancies WHERE shipment_id=:sid ORDER BY id"),p)).all()
            await session.commit()
    finally:
        await engine.dispose()

if __name__ == "__main__":
    subprocess.run(["alembic","upgrade","0063_request_number"],check=True)
    cases=asyncio.run(seed())
    subprocess.run(["alembic","upgrade","head"],check=True)
    asyncio.run(verify(cases))
    print("Retained resolved extra and missing discrepancies: both receipt paths passed.")
