"""B11-2: grouped P09 through the actual HTTP routes under final runtime ACL."""
import os
from datetime import date
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Card
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_session
from medarchive.main import create_app
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_p09_grouped_http_lifecycle(pg_session):
    if not await pg_session.scalar(text(
        "SELECT to_regprocedure('public.medarchive_credential_command(uuid,uuid,text,text,integer,uuid,uuid)') IS NOT NULL"
    )):
        pytest.skip("Final target schema required")
    branch, _, archive, central, _, archivist, requester, courier = await seed_locations(pg_session)
    name = "P09 " + uuid4().hex
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name=name,
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active", custody_status="available")
             for _ in range(3)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [str(c.id) for c in cards]
    numbers = [c.card_number for c in cards]
    uid, aid, cid, destination = requester.id, archivist.id, courier.id, central.id
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
                            postgres_enabled=True, auth_backend="postgresql",
                            secret_key="grouped-http-integration-secret"))
    co_token = get_auth().create_session_token(requester)
    archive_token = get_auth().create_session_token(archivist)
    conn = await pg_session.connection()
    async with AsyncSession(bind=conn, expire_on_commit=False,
                            join_transaction_mode="create_savepoint") as session:
        async def override():
            # A new savepoint after each route commit must retain the runtime identity.
            await session.execute(text("SET LOCAL ROLE medarchive_runtime"))
            yield session
        app.dependency_overrides[get_pg_session] = override
        await session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await session.scalar(text(
            "SELECT has_table_privilege(current_user,'public.archive_requests','INSERT')"
        ))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            async def post(url, **data):
                result = await client.post(url, data={**data, "command_id": str(uuid4())})
                assert result.status_code == 303, result.text
                assert "message=" in result.headers["location"], result.headers["location"]

            async def status(table, ident):
                # Only constant test table names are used.
                return await session.scalar(text(f"SELECT status FROM {table} WHERE id=:id"), {"id": ident})

            client.cookies.set("session", co_token)
            await post("/requests/grouped/create")
            parent = await session.scalar(text("SELECT id FROM archive_requests WHERE requested_by=:id"), {"id": uid})
            assert parent is not None and await status("archive_requests", parent) == "draft"
            number = await session.scalar(text("SELECT request_number FROM archive_requests WHERE id=:id"), {"id": parent})
            assert isinstance(number, int) and number > 0
            display_number = f"P09-{number}"
            page = await client.get("/requests/grouped", params={"selected_request": str(parent), "query": name})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            await post("/requests/grouped/edit", request_id=str(parent), card_ids=ids)
            detail = await client.get("/requests/grouped", params={"selected_request": str(parent)})
            assert detail.status_code == 200
            assert f"Заявка {display_number}" in detail.text and all(n in detail.text for n in numbers)
            await post("/requests/grouped/submit", request_id=str(parent))
            assert await status("archive_requests", parent) == "submitted"
            client.cookies.set("session", archive_token)
            page = await client.get("/requests/archive/grouped", params={"selected_request": str(parent)})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            assert f"Заявка № {display_number}" in page.text
            await post("/requests/archive/grouped/start", request_id=str(parent))
            assert await status("archive_requests", parent) == "processing"
            await post("/requests/archive/grouped/draft", request_id=str(parent), courier_id=str(cid))
            shipment = await session.scalar(text("SELECT id FROM shipments WHERE request_id=:id"), {"id": parent})
            assert shipment is not None and await status("shipments", shipment) == "draft"
            await post("/requests/archive/grouped/handover", request_id=str(parent), shipment_id=str(shipment))
            assert await status("shipments", shipment) == "in_transit"
            items = list((await session.scalars(text(
                "SELECT request_item_id FROM shipment_cards WHERE shipment_id=:id ORDER BY card_id"
            ), {"id": shipment})).all())
            assert len(items) == 3
            client.cookies.set("session", co_token)
            for url in ("/requests/grouped?period_from=&period_to=&mode=all", "/central/receive/grouped?period_from=&period_to=&mode=all", "/shipments?created_from=&created_to=&status=draft"):
                assert (await client.get(url)).status_code == 200
            for path, left, right in (("/requests/grouped", "period_from", "period_to"), ("/central/receive/grouped", "period_from", "period_to"), ("/shipments", "created_from", "created_to")):
                assert (await client.get(path, params={left: "2020-01-01", right: ""})).status_code == 200
                assert (await client.get(path, params={left: "", right: "2099-12-31"})).status_code == 200
                assert (await client.get(path, params={left: "invalid"})).status_code == 422
            registry = await client.get("/central/receive/grouped")
            assert registry.status_code == 200 and f"selected_shipment={shipment}" in registry.text
            assert f"<td>{display_number}</td>" in registry.text
            page = await client.get("/central/receive/grouped", params={"selected_shipment": str(shipment)})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            assert "Ответственность: Курьер — " in page.text
            assert "Ответственность: Архив" not in page.text
            await post("/central/receive/grouped/confirm", shipment_id=str(shipment), item_ids=[str(items[0])])
            partial_page = await client.get("/central/receive/grouped", params={"selected_shipment": str(shipment)})
            assert partial_page.status_code == 200
            assert "Ответственность: ЦО" in partial_page.text and "Ответственность: Курьер — " in partial_page.text
            assert await status("shipments", shipment) == "partially_received"
            assert await status("archive_requests", parent) == "processing"
            await post("/central/receive/grouped/confirm", shipment_id=str(shipment), item_ids=[str(i) for i in items[1:]])
            assert await status("shipments", shipment) == "received"
            assert await status("archive_requests", parent) == "completed"
            assert await session.scalar(text("SELECT request_number FROM archive_requests WHERE id=:id"), {"id": parent}) == number
            assert not await session.scalar(text(
                "SELECT EXISTS(SELECT 1 FROM archive_request_items WHERE request_id=:id AND reservation_active)"
            ), {"id": parent})
            assert await session.scalar(text("""
                SELECT count(*) FROM cards c JOIN shipment_cards sc ON sc.card_id=c.id
                WHERE sc.shipment_id=:id AND c.current_location_id=:destination
                AND c.current_shipment_id IS NULL
            """), {"id": shipment, "destination": destination}) == 3
        await session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
