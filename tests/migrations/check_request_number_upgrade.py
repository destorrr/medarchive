"""CI regression: migrate committed P09 data from 0062 to 0063.

Run only against a fresh disposable database specified by MEDARCHIVE_DATABASE_URL.
"""
import asyncio
import os
import subprocess
from datetime import date
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from tests.adapters.test_postgresql_shipment_workflow import seed_locations


BASE = "0062_grouped_complete_empty"
HEAD = "0063_request_number"
URL = os.environ["MEDARCHIVE_DATABASE_URL"]


def alembic(*args, check=True):
    return subprocess.run(["alembic", *args], check=check, capture_output=not check, text=True)


async def seed():
    engine = create_async_engine(URL)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            branch, _, archive, _, _, archivist, requester, courier = await seed_locations(session)
            cards = [
                Card(card_number=uuid4().hex, full_name="Synthetic migration patient",
                     date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                     current_location_id=archive.id, status="active", custody_status="available")
                for _ in range(4)
            ]
            session.add_all(cards)
            await session.flush()
            service = PostgreSQLGroupedRequests(session)
            for card in cards[:3]:
                rid = await service.create_draft(actor_id=requester.id, card_ids=[card.id])
                await service.submit(request_id=rid, actor_id=requester.id)
                await service.start_processing(request_id=rid, actor_id=archivist.id)
                sid = await service.create_fulfillment_draft(request_id=rid, actor_id=archivist.id, courier_id=courier.id)
                await service.handover(shipment_id=sid, actor_id=archivist.id)
                item = await session.scalar(text("SELECT request_item_id FROM shipment_cards WHERE shipment_id=:id"), {"id": sid})
                await service.confirm_bulk_receipt(shipment_id=sid, actor_id=requester.id, item_ids=[item])
            await service.create_draft(actor_id=requester.id, card_ids=[cards[3].id])
            await session.commit()
            rows = (await session.execute(text("SELECT id,status,created_at FROM archive_requests ORDER BY created_at,id"))).all()
            assert len(rows) == 4
            assert [r.status for r in rows].count("completed") == 3
            return rows, requester.id
    finally:
        await engine.dispose()


async def verify(expected, actor, *, create=False):
    engine = create_async_engine(URL)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            assert await session.scalar(text("SELECT version_num FROM alembic_version")) == HEAD
            rows = (await session.execute(text("SELECT id,status,created_at,request_number FROM archive_requests ORDER BY created_at,id"))).all()
            assert [tuple(r[:3]) for r in rows] == [tuple(r) for r in expected]
            assert [r.request_number for r in rows] == list(range(1, len(expected)+1))
            schema = (await session.execute(text("""
                SELECT data_type,is_nullable,is_identity,identity_generation
                FROM information_schema.columns WHERE table_schema='public'
                AND table_name='archive_requests' AND column_name='request_number'
            """))).one()
            assert tuple(schema) == ("bigint", "NO", "YES", "ALWAYS")
            assert await session.scalar(text("""
                SELECT count(*) FROM pg_constraint WHERE conrelid='public.archive_requests'::regclass
                AND convalidated AND ((conname='uq_archive_request_number' AND contype='u')
                OR (conname='ck_archive_request_number_positive' AND contype='c'))
            """)) == 2
            seq = (await session.execute(text("SELECT last_value,is_called FROM archive_requests_request_number_seq"))).one()
            assert tuple(seq) == (len(expected), True)
            assert await session.scalar(text("SELECT count(*) FROM shipments WHERE request_id IS NOT NULL AND status='received'")) == 3
            if create:
                draft = next(r.id for r in expected if r.status == "draft")
                service = PostgreSQLGroupedRequests(session)
                await service.cancel(request_id=draft, actor_id=actor)
                new_id = await service.create_draft(actor_id=actor, card_ids=[])
                assert await session.scalar(text("SELECT request_number FROM archive_requests WHERE id=:id"), {"id": new_id}) == 5
                await session.commit()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    alembic("upgrade", BASE)
    expected, actor = asyncio.run(seed())
    alembic("upgrade", "head")
    asyncio.run(verify(expected, actor))
    alembic("upgrade", "head")
    asyncio.run(verify(expected, actor))
    failed = alembic("downgrade", BASE, check=False)
    assert failed.returncode != 0 and "Restore a verified pre-upgrade backup" in failed.stderr, failed.stderr
    asyncio.run(verify(expected, actor, create=True))
    print("Populated request numbering migration, repeat upgrade and downgrade refusal passed.")
