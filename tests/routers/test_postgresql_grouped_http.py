"""B11-2: grouped P09 through the actual HTTP routes under final runtime ACL."""
import os
import re
from datetime import date
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Branch, Card, Courier, User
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
    replacement = Courier(full_name="Synthetic replacement courier", is_active=True)
    inactive = Courier(full_name="Synthetic inactive courier", is_active=False)
    peer = User(username=f"archive-{uuid4().hex}", password_hash="x",
                full_name="Synthetic archive peer", role="archive", is_active=True)
    pg_session.add_all([other, replacement, inactive, peer])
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
    peer_token = get_auth().create_session_token(peer)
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
            if recipient == "branch":
                search = await client.get("/search")
                assert search.status_code == 200 and 'href="/search"' in search.text
                assert "Поиск карт" in search.text
            await post("/requests/grouped/create")
            parent = await session.scalar(text("SELECT id FROM archive_requests WHERE requested_by=:id"), {"id": uid})
            assert parent is not None and await status("archive_requests", parent) == "draft"
            number = await session.scalar(text("SELECT request_number FROM archive_requests WHERE id=:id"), {"id": parent})
            assert isinstance(number, int) and number > 0
            display_number = f"P09-{number}"
            page = await client.get("/requests/grouped", params={"selected_request": str(parent), "query": name})
            assert page.status_code == 200 and all(n in page.text for n in numbers)
            assert (extra.card_number in page.text) == (recipient == "central_office")
            filtered_detail = await client.get("/requests/grouped", params={
                "selected_request": str(parent), "mode": "all", "period_from": "2020-01-01"
            })
            assert 'href="/requests/grouped?period_from=2020-01-01&amp;mode=all"' in filtered_detail.text
            await post("/requests/grouped/edit", request_id=str(parent), card_ids=ids[:1])
            refreshed = await client.get("/requests/grouped", params={"selected_request": str(parent), "query": name})
            assert refreshed.status_code == 200
            matches = refreshed.text.split('id="co-matches"', 1)[1].split('id="draft-composition"', 1)[0]
            assert numbers[0] not in matches and all(n in matches for n in numbers[1:])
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
            filtered_archive = await client.get("/requests/archive/grouped", params={
                "selected_request": str(parent), "register": "all"
            })
            assert 'href="/requests/archive/grouped?register=all"' in filtered_archive.text
            await post("/requests/archive/grouped/start", request_id=str(parent))
            assert await status("archive_requests", parent) == "processing"
            processing = await client.get("/requests/archive/grouped", params={"selected_request": str(parent)})
            assert 'class="table-wrap issue-table"' in processing.text and 'name="issue_' not in processing.text
            assert processing.text.count('aria-label="Изменить результат ') == len(ids)
            assert (await client.post("/requests/archive/grouped/new-box", data={"request_id": str(parent)})).status_code == 400
            assert '/requests/archive/grouped/draft"' not in processing.text
            pending = await session.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r AND status='pending'"), {"r":parent})
            await post("/requests/archive/grouped/found", request_id=str(parent), item_ids=[str(i) for i in pending])
            malformed = await client.post("/requests/archive/grouped/draft", data={
                "request_id": str(parent), "courier_id": str(cid), f"issue_{uuid4()}": [str(uuid4()), str(uuid4())]
            })
            assert "error=" in malformed.headers["location"]
            await post("/requests/archive/grouped/draft", request_id=str(parent), courier_id=str(cid))
            shipment = await session.scalar(text("SELECT id FROM shipments WHERE request_id=:id"), {"id": parent})
            assert shipment is not None and await status("shipments", shipment) == "draft"
            forged = await client.post("/requests/archive/grouped/handover", data={
                "request_id": str(uuid4()), "shipment_id": str(shipment), "command_id": str(uuid4())
            })
            assert "error=" in forged.headers["location"] and await status("shipments", shipment) == "draft"
            print_url = f"/shipments/{shipment}/register"
            draft = await client.get("/requests/archive/grouped", params={"selected_request": str(parent)})
            assert draft.status_code == 200 and print_url in draft.text
            change_url = "/requests/archive/grouped/courier"
            form_marker = 'action="' + change_url + '"'
            detail_url = f"/shipments/{shipment}"
            change_link = f"/requests/archive/grouped?selected_request={parent}#change-courier"
            assert form_marker in draft.text and str(replacement.id) in draft.text
            assert str(inactive.id) not in draft.text
            assert change_link in (await client.get(detail_url)).text
            params = {"request_id": str(parent), "shipment_id": str(shipment)}
            async def current_courier():
                return await session.scalar(text("SELECT courier_id FROM shipments WHERE id=:id"), {"id": shipment})
            async def composition():
                return (await session.execute(text("""
                    SELECT request_item_id,card_id,box_id FROM shipment_cards
                    WHERE shipment_id=:id ORDER BY card_id
                """), {"id": shipment})).all()
            original_composition = await composition()
            assert len(original_composition) == 3 and all(not row.box_id for row in original_composition)
            assert not await session.scalar(text("SELECT count(*) FROM shipment_boxes WHERE shipment_id=:id"), {"id": shipment})
            client.cookies.set("session", peer_token)
            assert form_marker not in (await client.get(f"/requests/archive/grouped?selected_request={parent}")).text
            assert change_link not in (await client.get(detail_url)).text
            rejected = await client.post(change_url, data={**params, "courier_id": str(replacement.id)})
            assert "error=" in rejected.headers["location"] and await current_courier() == cid
            client.cookies.set("session", archive_token)
            rejected = await client.post(change_url, data={**params, "courier_id": str(inactive.id)})
            assert "error=" in rejected.headers["location"] and await current_courier() == cid
            await post(change_url, **params, courier_id=str(replacement.id))
            assert await current_courier() == replacement.id
            assert await composition() == original_composition
            assert await status("shipments", shipment) == "draft"
            assert await status("archive_requests", parent) == "processing"
            assert await session.scalar(text("""
                SELECT courier_name FROM grouped_fulfillment_courier_snapshot WHERE shipment_id=:id
            """), {"id": shipment}) == replacement.full_name
            assert replacement.full_name in (await client.get(detail_url)).text
            assert replacement.full_name in (await client.get(f"/requests/archive/grouped?selected_request={parent}")).text
            assert not await session.scalar(text(
                "SELECT has_table_privilege(current_user,'public.command_ledger','SELECT')"
            ))
            # Only the isolated test owner may inspect the protected ledger.
            await session.execute(text("RESET ROLE"))
            try:
                assert await session.scalar(text("""
                    SELECT count(*) FROM command_ledger
                    WHERE command_type='grouped_fulfill.courier'
                      AND result_envelope->'result_payload'->>'shipment_id'=:id
                """), {"id": str(shipment)}) == 1
            finally:
                await session.execute(text("SET LOCAL ROLE medarchive_runtime"))
            roster = await client.get(print_url)
            assert roster.status_code == 200 and roster.text.count(name) == 3
            assert display_number in roster.text and "Отправление №" in roster.text
            assert "Отправитель" not in roster.text and unit.name in roster.text
            assert "private, no-store" in roster.headers["cache-control"]
            assert "Маркировка" not in roster.text and not re.search(r"\b1980\b", roster.text)
            assert re.findall(r"<td>(.*?)</td>", roster.text) == [
                value for n, card in enumerate(sorted(numbers), 1) for value in (str(n), card, name)
            ]
            client.cookies.set("session", requester_token)
            assert (await client.get(print_url)).status_code == 403
            client.cookies.set("session", archive_token)
            await post("/requests/archive/grouped/handover", request_id=str(parent), shipment_id=str(shipment))
            assert await status("shipments", shipment) == "in_transit"
            assert form_marker not in (await client.get(f"/requests/archive/grouped?selected_request={parent}")).text
            assert change_link not in (await client.get(detail_url)).text
            rejected = await client.post(change_url, data={**params, "courier_id": str(cid)})
            assert "error=" in rejected.headers["location"] and await current_courier() == replacement.id
            assert await composition() == original_composition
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
            params = {"shipment_id": str(shipment), "composition_mismatch": "false"}
            assert "/receive/box" not in page.text and "/receive/issue" in page.text
            assert (await client.post("/receive/issue", data=params)).status_code == 422
            valid = dict(**params, actual_count="3", command_id=str(uuid4()))
            for invalid in ({"actual_count": ["2", "3"]}, {"composition_mismatch": ["true", "false"]},
                            {"card_id": ids[0]}, {"box_id": str(uuid4())}):
                assert (await client.post("/receive/issue", data=valid | invalid)).status_code == 422
            for count, mismatch in [(2, "false"), (3, "true")]:
                attempt = await client.post("/receive/issue", data={
                    **params, "actual_count": count, "composition_mismatch": mismatch, "command_id": str(uuid4())
                })
                assert "error=" in attempt.headers["location"]
                rejected = await client.get(attempt.headers["location"])
                assert "Отправление не принято" in rejected.text and "Ответственность: Курьер" in rejected.text
                assert await status("shipments", shipment) == "in_transit"
                assert await status("archive_requests", parent) == "processing"
            await post("/receive/issue", **params, actual_count=3)
            await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            received = await client.get(register_url, params={"selected_shipment": str(shipment)})
            recipient_label = "ЦО" if recipient == "central_office" else branch.name
            assert f"Ответственность: {recipient_label}" in received.text and "/receive/issue" not in received.text
            assert name in (await client.get(print_url)).text
            client.cookies.set("session", archive_token)
            assert (await client.get(print_url)).status_code == 403
            client.cookies.set("session", requester_token)
            detail = await client.get(f"/shipments/{shipment}")
            assert branch.name in detail.text and "2024" in detail.text
            assert detail.status_code == 200 and "Исправить ошибочную приёмку" in detail.text
            eid = await session.scalar(text("""
                SELECT id FROM domain_events WHERE aggregate_id=:sid AND event_type='shipment.received'
            """), {"sid": shipment})
            await post(f"/shipments/{shipment}/correct-issue", original_event_id=eid, reason="Ошибочное подтверждение")
            corrected = await client.get(f"/shipments/{shipment}")
            assert "Повторная сверка отправления" in corrected.text
            assert "Хронология" not in corrected.text and 'href="/history/' not in corrected.text
            assert await status("shipments", shipment) == "in_transit"
            assert await status("archive_requests", parent) == "processing"
            await session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            await post("/receive/issue", **params, actual_count=3)
            assert await status("shipments", shipment) == "received"
            second_receipt = await client.get(f"/shipments/{shipment}")
            assert "Исправление уже использовано" in second_receipt.text and "correct-issue" not in second_receipt.text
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
                new = await client.post("/packing/new-box", data={"packing_mode": "mixed", "command_id": str(uuid4())})
                assert new.status_code == 303
                bid = await session.scalar(text("SELECT id FROM boxes WHERE current_location_id=:id"), {"id": location.id})
                for card_id in ids[:2]:
                    added = await client.post("/packing/add-existing", data={"box_id": str(bid), "card_id": card_id})
                    assert added.status_code == 303
                page = await client.get("/transfer")
                assert 'data-kind="central_office"' in page.text and 'data-mode="mixed"' in page.text
                assert 'name="to_location_id"' not in page.text
                forged = await client.post("/transfer/drafts", data=dict(box_id=[str(bid)], box_courier=[str(cid)],
                                          to_location_id=str(archive.id), command_id=str(uuid4())))
                assert forged.status_code == 422
                await post("/transfer/drafts", box_id=[str(bid)], box_courier=[str(cid)])
                next_ship = await session.scalar(text(
                    "SELECT id FROM shipments WHERE from_location_id=:loc AND request_id IS NULL"
                ), {"loc": location.id})
                await post(f"/transfer/draft/{next_ship}/handover")
                client.cookies.set("session", outsider_token)
                assert str(next_ship) in (await client.get("/central/receive")).text
                await post("/receive/box", shipment_id=str(next_ship), box_id=str(bid), actual_count=2)
                assert await status("archive_requests", parent) == "completed"
            for path in ("/central/custody", "/central/packing"):
                assert (await client.get(path)).status_code == 200
        await session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
