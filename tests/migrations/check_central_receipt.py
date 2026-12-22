"""Populate 0074, verify a lossless upgrade and keep a real legacy box for print checks."""
import asyncio
import os
from datetime import date
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import seed_locations
from tests.migrations.check_request_results import snapshot


async def state(db):
    return await snapshot(db) + [list((await db.execute(text(statement))).all()) for statement in (
        "SELECT * FROM shipment_boxes ORDER BY box_id",
        "SELECT * FROM boxes ORDER BY id",
        "SELECT * FROM cards ORDER BY id",
        "SELECT * FROM box_card_memberships ORDER BY id",
        "SELECT * FROM box_receipt_invalidations ORDER BY receipt_event_id",
    )]


async def exercise(previous=None, *, upgraded=False):
    engine = create_async_engine(os.environ["MEDARCHIVE_DATABASE_URL"])
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
            flow = PostgreSQLShipmentWorkflow(db)
            revision = await db.scalar(text("SELECT version_num FROM alembic_version"))
            if previous is None:
                assert revision == "0074_request_results"
                org, source, _, dest, sender, _, office, courier = await seed_locations(db)
                org.name = "Browser Test Branch"
                cards = [Card(service_year=2023, card_number=code, full_name="Одинаковое Имя",
                              date_of_birth=date(1983, 5, 23), origin_branch_id=org.id,
                              current_location_id=source.id, status="active") for code in ("P08-LEGACY", "P08-TRANSIT")]
                db.add_all(cards)
                await db.flush()
                await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
                boxes = [(await flow.create_box(location_id=source.id, actor_id=sender.id,
                                                card_ids=[card.id])).id for card in cards]
                shipment = await flow.create_draft(from_location_id=source.id, to_location_id=dest.id,
                                                   issued_by=sender.id, courier_id=courier.id)
                for box in boxes:
                    await flow.add_box(shipment_id=shipment.id, box_id=box, actor_id=sender.id)
                await flow.hand_over(shipment_id=shipment.id, actor_id=sender.id)
                args = dict(shipment_id=shipment.id, actor_id=office.id, actual_count=1)
                key = uuid4()
                result = await flow.receive_box(**args, box_id=boxes[0], command_id=key)
                assert result["accepted"]
                await db.execute(text("RESET ROLE"))
                return await state(db), args, boxes, key, result

            before, args, boxes, key, result = previous
            assert revision == ("0076_local_consistency" if upgraded else "0075_central_receipt")
            assert before == await state(db)
            await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
            assert await flow.receive_box(**args, box_id=boxes[0], command_id=key) == result
            if not upgraded:
                assert (await flow.receive_box(**args, box_id=boxes[1]))["auto_unpacked"]
            await db.execute(text("RESET ROLE"))
            for box, expected in zip(boxes, [("active", 1), ("written_off", 0)], strict=True):
                assert (await db.execute(text("""
                    SELECT status,(SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL)
                    FROM boxes WHERE id=:b
                """), {"b":box})).one() == expected
            return await state(db), args, boxes, key, result
    finally:
        await engine.dispose()


if __name__ == "__main__":
    config = Config("alembic.ini")
    command.upgrade(config, "0074_request_results")
    previous = asyncio.run(exercise())
    command.upgrade(config, "0075_central_receipt")
    received = asyncio.run(exercise(previous))
    command.upgrade(config, "head")
    asyncio.run(exercise(received, upgraded=True))
    print("0075 retained 0074 data, replay and legacy composition, unpacked the outstanding box")
