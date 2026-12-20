"""Rehearse 0073 -> 0074 with committed synthetic issues in a fresh CI database."""
import asyncio
import os
from datetime import date
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import seed_locations


async def snapshot(db):
    return [list((await db.execute(text(statement))).all()) for statement in (
        "SELECT * FROM shipments ORDER BY id",
        "SELECT * FROM shipment_cards ORDER BY shipment_id,card_id",
        "SELECT * FROM archive_requests ORDER BY id",
        "SELECT id,request_id,card_id,status,extracted_at,resolved_at FROM archive_request_items ORDER BY id",
        "SELECT * FROM command_ledger ORDER BY command_id",
        "SELECT * FROM domain_events ORDER BY id",
    )]


async def exercise(state=None):
    engine = create_async_engine(os.environ["MEDARCHIVE_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as db, db.begin():
            requests = PostgreSQLGroupedRequests(db)
            flow = PostgreSQLShipmentWorkflow(db)
            revision = await db.scalar(text("SELECT version_num FROM alembic_version"))
            if state is None:
                assert revision == "0073_archive_issue"
                origin, _, archive, _, author, worker, _, courier = await seed_locations(db)
                cards = [Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic upgrade",
                              date_of_birth=date(1980, 1, 1), origin_branch_id=origin.id,
                              current_location_id=archive.id, status="active") for _ in range(3)]
                db.add_all(cards)
                await db.flush()
                actor = worker.id
                destination = await flow.create_box(location_id=archive.id, actor_id=actor)
                for index, card in enumerate(cards):
                    rid = await requests.create_draft(actor_id=author.id, card_ids=[card.id])
                    await requests.submit(actor_id=author.id, request_id=rid)
                    await requests.start_processing(actor_id=actor, request_id=rid)
                    if index == 0:
                        missing = await db.scalar(text("SELECT id FROM archive_request_items WHERE request_id=:r"),
                                                  {"r": rid})
                        await requests.mark_not_found(actor_id=actor, request_id=rid, item_id=missing)
                        await requests.complete_empty(actor_id=actor, request_id=rid)
                        closed = rid
                    else:
                        sid = await requests.create_fulfillment_draft(actor_id=actor, request_id=rid,
                                                                      courier_id=courier.id)
                        if index == 1:
                            await requests.handover(actor_id=actor, shipment_id=sid)
                assert not await db.scalar(text("SELECT reservation_active FROM archive_request_items WHERE id=:i"),
                                           {"i": missing})
                return await snapshot(db), actor, closed, missing, destination.id, rid, sid, courier.id

            before, actor, closed, missing, box, rid, sid, courier = state
            assert revision == "0074_request_results"
            assert before == await snapshot(db)
            assert await db.scalar(text("SELECT reservation_active FROM archive_request_items WHERE id=:i"),
                                   {"i": missing})
            await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
            await requests.locate(actor_id=actor, request_id=closed, item_id=missing, box_id=box)
            await requests.reopen(actor_id=actor, request_id=rid, shipment_id=sid)
            new = await requests.create_fulfillment_draft(actor_id=actor, request_id=rid, courier_id=courier)
            assert new != sid
            await requests.handover(actor_id=actor, request_id=rid, shipment_id=new)
            assert await db.scalar(text("SELECT count(*) FROM shipments WHERE handed_over_at IS NOT NULL")) == 2
    finally:
        await engine.dispose()


if __name__ == "__main__":
    config = Config("alembic.ini")
    command.upgrade(config, "0073_archive_issue")
    previous = asyncio.run(exercise())
    command.upgrade(config, "0074_request_results")
    asyncio.run(exercise(previous))
    print("0074 upgrade retained the issued and prepared manifests, missing card, events and ledger")
