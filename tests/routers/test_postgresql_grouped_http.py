"""B11-2: grouped P09 through the actual HTTP routes under final runtime ACL."""
import os
from datetime import date
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Branch, Card
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_session
from medarchive.main import create_app
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
@pytest.mark.parametrize("recipient", ["central_office", "branch"])
async def test_p09_grouped_http_lifecycle(pg_session, recipient):
    if not await pg_session.scalar(text(
        "SELECT to_regprocedure('public.medarchive_credential_command(uuid,uuid,text,text,integer,uuid,uuid)') IS NOT NULL"
    )):
        pytest.skip("Final target schema required")
    branch, location, archive, central, author, archivist, office, courier = await seed_locations(pg_session)
    requester, outsider = (author, office) if recipient == "branch" else (office, author)
    unit = location if recipient == "branch" else central
    other = Branch(id=uuid4(), code=uuid4().hex[:8], name="Synthetic second branch")
    pg_session.add(other)
    await pg_session.flush()
    name = "P09 " + uuid4().hex
    cards = [Card(service_year=2024, card_number=uuid4().hex, full_name=name,
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active", custody_status="available")
             for _ in range(3)]
    extra = Card(service_year=2025, card_number=uuid4().hex, full_name=name,
                 date_of_birth=date(1980, 1, 1), origin_branch_id=other.id,
                 current_location_id=archive.id, status="active", custody_status="available")
    pg_session.add_all([*cards, extra])
    await pg_session.flush()
    ids = [str(c.id) for c in cards]
    numbers = [c.card_number for c in cards]
    uid, aid, cid, destination = requester.id, archivist.id, courier.id, unit.id
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
                            postgres_enabled=True, auth_backend="postgresql",
                            secret_key="grouped-http-integration-secret"))
    requester_token = get_auth().create_session_token(requester)
    outsider_token = get_auth().create_session_token(outsider)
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

            client.cookies.set("session", requester_token)
            await post("/requests/grouped/create")
            parent = await session.scalar(text("SELECT id FROM archive_requests WHERE requested_by=:id"), {"id": uid})
            assert parent is not None and await status("archive_requests", parent) == "draft"
            number = await session.scalar(text("SELECT request_number FROM archive_requests WHERE id=:id"), {"id": parent})
            assert isinstance(number, int) and number > 0
            display_number = f"P09-{number}"
            page = await client.get("/requests/grouped", params={"selected_request": str(parent), "query": name})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            assert (extra.card_number in page.text) == (recipient == "central_office")
            await post("/requests/grouped/edit", request_id=str(parent), card_ids=ids)
            detail = await client.get("/requests/grouped", params={"selected_request": str(parent)})
            assert detail.status_code == 200
            assert f"Заявка {display_number}" in detail.text and all(n in detail.text for n in numbers)
            await post("/requests/grouped/submit", request_id=str(parent))
            assert await status("archive_requests", parent) == "submitted"
            client.cookies.set("session", outsider_token)
            assert (await client.get(f"/requests/grouped?selected_request={parent}")).status_code == 404
            client.cookies.set("session", archive_token)
            page = await client.get("/requests/archive/grouped", params={"selected_request": str(parent)})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            assert f"Заявка № {display_number}" in page.text
            await post("/requests/archive/grouped/start", request_id=str(parent))
            assert await status("archive_requests", parent) == "processing"
            for _ in range(2):
                await post("/requests/archive/grouped/new-box", request_id=str(parent))
            boxes = (await session.scalars(text(
                "SELECT id FROM boxes WHERE current_location_id=:loc ORDER BY id"
            ), {"loc": archive.id})).all()
            assert len(boxes) == 2
            positions = (await session.scalars(text(
                "SELECT id FROM archive_request_items WHERE request_id=:rid ORDER BY card_id"
            ), {"rid": parent})).all()
            assignments = {f"issue_{p}": str(boxes[min(i, 1)]) for i, p in enumerate(positions)}
            malformed = await client.post("/requests/archive/grouped/draft", data={
                **assignments, "request_id": str(parent), "courier_id": str(cid),
                f"issue_{positions[0]}": [str(boxes[0]), str(boxes[1])]
            })
            assert "error=" in malformed.headers["location"]
            await post("/requests/archive/grouped/draft", request_id=str(parent), courier_id=str(cid), **assignments)
            shipment = await session.scalar(text("SELECT id FROM shipments WHERE request_id=:id"), {"id": parent})
            assert shipment is not None and await status("shipments", shipment) == "draft"
            print_url = f"/boxes/{boxes[0]}/register"
            draft = await client.get("/requests/archive/grouped", params={"selected_request": str(parent)})
            assert draft.status_code == 200 and print_url in draft.text
            roster = await client.get(print_url)
            assert roster.status_code == 200 and name in roster.text and branch.name not in roster.text
            client.cookies.set("session", requester_token)
            assert (await client.get(print_url)).status_code == 403
            client.cookies.set("session", archive_token)
            await post("/requests/archive/grouped/handover", request_id=str(parent), shipment_id=str(shipment))
            assert await status("shipments", shipment) == "in_transit"
            assert (await client.get(print_url)).status_code == 404
            items = list((await session.scalars(text(
                "SELECT request_item_id FROM shipment_cards WHERE shipment_id=:id ORDER BY card_id"
            ), {"id": shipment})).all())
            assert len(items) == 3
            client.cookies.set("session", outsider_token)
            assert (await client.get(f"/receive?selected_shipment={shipment}")).status_code == 404
            client.cookies.set("session", requester_token)
            register_url = "/central/receive/grouped" if recipient == "central_office" else "/branch/receive"
            for url in ("/requests/grouped?period_from=&period_to=&mode=all", "/shipments?created_from=&created_to=&status=draft"):
                assert (await client.get(url)).status_code == 200
            for path, left, right in (("/requests/grouped", "period_from", "period_to"), ("/shipments", "created_from", "created_to")):
                assert (await client.get(path, params={left: "2020-01-01", right: ""})).status_code == 200
                assert (await client.get(path, params={left: "", right: "2099-12-31"})).status_code == 200
                assert (await client.get(path, params={left: "invalid"})).status_code == 422
            if recipient == "central_office":
                for left, right in [("", ""), ("2020-01-01", ""), ("", "2099-12-31")]:
                    assert (await client.get(register_url, params={"period_from": left, "period_to": right, "mode": "all"})).status_code == 200
                assert (await client.get(register_url, params={"period_from": "invalid"})).status_code == 422
            registry = await client.get(register_url)
            assert registry.status_code == 200 and f"selected_shipment={shipment}" in registry.text
            if recipient == "central_office":
                assert f"<td>{display_number}</td>" in registry.text
            page = await client.get(register_url, params={"selected_shipment": str(shipment)})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            assert "Ответственность: Курьер — " in page.text
            assert "Ответственность: Архив" not in page.text
            for retired in ("/requests/create", "/requests/unpack-card", "/requests/fulfill", "/requests/not-found",
                            "/central/receive/grouped/confirm", "/central/receive/confirm",
                            "/receive/confirm", "/branch/receive/confirm", f"/shipments/{shipment}/reconfirm-receipt"):
                assert (await client.post(retired, data={"shipment_id": str(shipment)})).status_code in (404, 405)
            params = {"shipment_id": str(shipment), "box_id": str(boxes[0])}
            assert (await client.post("/receive/box", data=params)).status_code == 422
            mismatch = await client.post("/receive/box", data={**params, "box_id": str(boxes[1]),
                                                                    "actual_count": 2, "composition_mismatch": "true"})
            assert "error=" in mismatch.headers["location"]
            assert "состав расходится" in (await client.get(mismatch.headers["location"])).text
            await post("/receive/box", **params, actual_count=1)
            partial_page = await client.get(register_url, params={"selected_shipment": str(shipment)})
            assert partial_page.status_code == 200
            assert name in (await client.get(print_url)).text
            client.cookies.set("session", archive_token)
            assert (await client.get(print_url)).status_code == 403
            client.cookies.set("session", requester_token)
            recipient_label = "ЦО" if recipient == "central_office" else branch.name
            assert f"Ответственность: {recipient_label}" in partial_page.text and "Ответственность: Курьер — " in partial_page.text
            assert await status("shipments", shipment) == "partially_received"
            assert await status("archive_requests", parent) == "processing"
            await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            await post("/receive/box", shipment_id=str(shipment), box_id=str(boxes[1]), actual_count=2)
            await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            detail = await client.get(f"/shipments/{shipment}")
            assert branch.name in detail.text and "2024" in detail.text
            assert detail.status_code == 200 and "Исправить ошибочную приёмку" in detail.text
            eid = await session.scalar(text("""
                SELECT id FROM domain_events WHERE aggregate_id=:sid AND event_type='shipment.box_received'
                  AND payload->>'box_id'=:box
            """), {"sid": shipment, "box": str(boxes[1])})
            await post(f"/shipments/{shipment}/correct-receipt", box_id=str(boxes[1]),
                       original_event_id=eid, reason_code="wrong_box")
            corrected = await client.get(f"/shipments/{shipment}")
            assert "Повторная сверка коробки" in corrected.text
            assert "Хронология" not in corrected.text and 'href="/history/' not in corrected.text
            assert await status("shipments", shipment) == "partially_received"
            assert await status("archive_requests", parent) == "processing"
            await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            await post("/receive/box", shipment_id=str(shipment), box_id=str(boxes[1]), actual_count=2)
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
            if recipient == "branch":
                page = await client.get("/transfer")
                assert 'data-kind="central_office"' in page.text and 'data-mode="mixed"' in page.text
                await post("/transfer/drafts", box_id=[str(boxes[1])], box_courier=[str(cid)],
                           to_location_id=str(central.id))
                next_ship = await session.scalar(text(
                    "SELECT id FROM shipments WHERE from_location_id=:loc AND request_id IS NULL"
                ), {"loc": location.id})
                await post(f"/transfer/draft/{next_ship}/handover")
                client.cookies.set("session", outsider_token)
                assert str(next_ship) in (await client.get("/central/receive")).text
                await post("/receive/box", shipment_id=str(next_ship), box_id=str(boxes[1]), actual_count=2)
                assert await status("archive_requests", parent) == "completed"
            for path in ("/central/custody", "/central/packing"):
                assert (await client.get(path)).status_code == 200
        await session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
