"""P07-07A. Run explicitly on a fresh current schema alongside the target contracts."""

from datetime import date
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card, User
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_session
from medarchive.main import create_app
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_writeoff import PostgreSQLCardWriteoffRequests
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from medarchive.services.postgresql_history import allowed, page
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


def account(role="admin", **kwargs):
    return User(username=uuid4().hex, password_hash="!", full_name="Synthetic admin", role=role, **kwargs)


@pytest.mark.asyncio
async def test_history_command(pg_session):
    db = pg_session
    _, _, _, _, user, archive, central, _ = await seed_locations(db)
    admin, inactive = account(), account(is_active=False)
    db.add_all([admin, inactive])
    await db.flush()
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    assert not await db.scalar(
        text("""SELECT has_table_privilege(current_user,'user_permissions','INSERT,UPDATE,DELETE')
        OR has_function_privilege(current_user,'medarchive_set_permission(uuid,uuid,text,boolean)','EXECUTE')""")
    )
    for actor in (user, archive, central, inactive):
        assert not await allowed(db, actor)
    assert await allowed(db, admin)

    async def invoke(actor=admin, target=user, code="history_view", enabled=True, key=None):
        return await db.scalar(
            text("""SELECT medarchive_set_permission_command(
            :a,:t,:code,:enabled,:k,:k)->>'result_code'"""),
            dict(a=actor.id, t=target.id, code=code, enabled=enabled, k=key or uuid4()),
        )

    assert await invoke(target=admin) == "self"
    assert await invoke(actor=inactive) == await invoke(actor=central) == "scope"
    assert await invoke(target=inactive) == "inactive"
    assert await invoke(code="bad") == "invalid_code"
    version = user.session_version
    key = uuid4()
    assert await invoke(key=key) == await invoke(key=key) == await invoke() == "success"
    assert await allowed(db, user)
    assert await invoke(enabled=False, key=key) == "idempotency_key_reused"
    assert await invoke(enabled=False) == "success"
    assert not await allowed(db, user)
    await db.refresh(user)
    assert user.session_version == version
    assert (
        await db.scalars(
            text("""SELECT event_type FROM admin_security_audit
        WHERE actor_user_id=:a AND target_user_id=:u AND payload->>'permission_code'='history_view'
        ORDER BY id"""),
            dict(a=admin.id, u=user.id),
        )
    ).all() == ["admin.permission_granted", "admin.permission_revoked"]
    assert await invoke(code="card_correct") == "success"
    await db.refresh(user)
    assert user.session_version == version + 1 and not await allowed(db, user)
    assert await invoke() == "success"
    await PostgreSQLAdminService(db).update_user(
        user.id, full_name="Changed", role="archive", branch_id=None, actor_id=admin.id
    )
    assert not await allowed(db, user)


def synthetic_card(branch, location):
    return Card(
        service_year=2024,
        card_number=uuid4().hex,
        full_name="Synthetic history",
        date_of_birth=date(1980, 1, 1),
        origin_branch_id=branch.id,
        current_location_id=location.id,
        status="active",
        custody_status="available",
    )


@pytest.mark.asyncio
async def test_scope_and_revocation(pg_session):
    db = pg_session
    branch, loc, archive, central, author, recipient, office, courier = await seed_locations(db)
    admin, peer = account(), account("branch", branch_id=branch.id)
    card = synthetic_card(branch, central)
    db.add_all([admin, peer, card])
    await db.flush()
    flow = PostgreSQLShipmentWorkflow(db)
    box = await flow.create_box(location_id=loc.id, actor_id=author.id, service_year=2024)
    request = await PostgreSQLGroupedRequests(db).create_draft(actor_id=author.id, card_ids=[])
    writeoff = await PostgreSQLCardWriteoffRequests(db).submit(
        actor_id=office.id, card_id=card.id, reason_code="lost"
    )
    ship = await flow.create_draft(
        from_location_id=loc.id, to_location_id=archive.id, courier_id=courier.id, issued_by=author.id
    )
    app = create_app(
        Config(
            database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="synthetic-history-test",
        )
    )

    async def override():
        yield db

    app.dependency_overrides[get_pg_session] = override
    paths = [
        f"/history/{kind}/{ident}"
        for kind, ident in zip(
            ("card", "box", "shipment", "archive_request", "card_writeoff_request"),
            (card.id, box.id, ship.id, request, writeoff),
            strict=True,
        )
    ]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for actor, visible in [
            (author, {1, 2, 3}),
            (recipient, {4}),
            (office, {0, 4}),
            (peer, {1}),
            (admin, set(range(5))),
        ]:
            client.cookies.set("session", get_auth().create_session_token(actor))
            if actor != admin:
                for path in paths:
                    assert (await client.get(path, headers={"HX-Request": "true"})).status_code == 403
                await PostgreSQLAdminService(db).set_permission(
                    actor.id, code="history_view", enabled=True, actor_id=admin.id
                )
            for i, path in enumerate(paths):
                response = await client.get(path)
                assert response.status_code == (200 if i in visible else 404), (
                    actor.role,
                    i,
                    response.text[:120],
                )
                if i in visible:
                    assert response.headers["cache-control"] == "private, no-store"
                    assert "history_actor" not in response.text
        assert (await client.get("/shipments")).status_code == 403
        landing = await client.get("/history")
        assert "/search?registry=shipments" in landing.text and 'href="/shipments"' not in landing.text
        client.cookies.set("session", get_auth().create_session_token(office))
        assert "Нет доступных событий" in (await client.get(paths[0])).text
        await flow.cancel_draft(shipment_id=ship.id, actor_id=author.id)
        await PostgreSQLGroupedRequests(db).cancel(request_id=request, actor_id=author.id)
        client.cookies.set("session", get_auth().create_session_token(author))
        assert "Отправление отменено" in (await client.get(paths[2])).text
        assert "Заявка отменена" in (await client.get(paths[3])).text
        client.cookies.set("session", get_auth().create_session_token(office))
        workflow = PostgreSQLCardWriteoffRequests(db)
        await workflow.start_processing(actor_id=recipient.id, request_id=writeoff)
        await PostgreSQLAdminService(db).set_permission(
            recipient.id, code="card_writeoff_execute", enabled=True, actor_id=admin.id
        )
        await workflow.execute(actor_id=recipient.id, request_id=writeoff)
        assert "Списание выполнено" in (await client.get(paths[4])).text
        assert "Карта списана" in (await client.get(paths[0])).text
        await PostgreSQLAdminService(db).set_permission(
            office.id, code="history_view", enabled=False, actor_id=admin.id
        )
        assert (await client.get(paths[0] + "?cursor=bad")).status_code == 403
        assert (await client.get("/writeoff")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [0, 1, 50, 51, 120])
async def test_keyset_snapshots(pg_session, size):
    db = pg_session
    branch, _, loc, _, _, actor, _, _ = await seed_locations(db)
    card = synthetic_card(branch, loc)
    admin = account()
    db.add_all([card, admin])
    await db.flush()
    await db.execute(
        text("""
        INSERT INTO domain_events(aggregate_type,aggregate_id,event_type,actor_user_id,occurred_at,payload)
        SELECT 'card',:id,'card.corrected',:actor,'2026-01-01 17:00+00',
               jsonb_build_object('reason','Тест '||n,'secret','НЕ ВЫВОДИТЬ')
        FROM generate_series(1,CAST(:size AS integer)) n
    """),
        dict(id=card.id, actor=actor.id, size=size),
    )
    actor.full_name = "Changed"
    actor.is_active = False
    await db.flush()
    items, cursor = await page(db, admin, "card", card.id, None)
    assert len(items) == min(50, size) and bool(cursor) == (size > 50)
    await db.execute(
        text("""INSERT INTO domain_events(aggregate_type,aggregate_id,event_type,occurred_at,payload)
        VALUES('card',:id,'future.unknown','2026-01-01 17:00+00','{"reason":"НЕ ВЫВОДИТЬ"}')"""),
        dict(id=card.id),
    )
    while cursor:
        earlier, cursor = await page(db, admin, "card", card.id, cursor)
        items.extend(earlier)
    assert [i["reason"] for i in items] == [f"Тест {i}" for i in range(size, 0, -1)]
    for item in items:
        assert item["actor"] == "Archive user" and item["unit"] == "Archive"
        assert item["timestamp"].day == 2 and item["timestamp"].hour == 0
    latest = (await page(db, admin, "card", card.id, None))[0][0]
    assert latest["action"] == "Изменение объекта" and not latest["reason"]
    assert "НЕ ВЫВОДИТЬ" not in str([latest, items])


@pytest.mark.asyncio
async def test_scope_loss_between_pages_and_discrepancy_source(pg_session):
    import re
    from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService

    db = pg_session
    _, loc, archive, _, author, recipient, _, courier = await seed_locations(db)
    admin = account()
    db.add(admin)
    await db.flush()
    flow = PostgreSQLShipmentWorkflow(db)
    box = await flow.create_box(location_id=loc.id, actor_id=author.id, service_year=2024)
    card, _ = await PostgreSQLCardIntakeService(db).register_manual(
        actor_id=author.id,
        box_id=box.id,
        card_number="P07",
        full_name="Пациент Контрольный",
        birth_date="1980-01-01",
        phone="",
        confirmed=True,
    )
    await db.execute(
        text("""INSERT INTO domain_events(aggregate_type,aggregate_id,event_type,actor_user_id,payload)
        SELECT 'card',:id,'card.corrected',:actor,jsonb_build_object('reason',repeat('Я',450))
        FROM generate_series(1,51)"""),
        dict(id=card.id, actor=author.id),
    )
    await db.execute(
        text("""INSERT INTO domain_events(aggregate_type,aggregate_id,event_type,actor_user_id,payload)
        VALUES('card',:id,'card.corrected',:actor,'{"reason":"FOREIGN-SECRET"}')"""),
        dict(id=card.id, actor=recipient.id),
    )
    service = PostgreSQLAdminService(db)
    await service.set_permission(author.id, code="history_view", enabled=True, actor_id=admin.id)
    app = create_app(
        Config(
            database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="synthetic-history-test",
        )
    )

    async def override():
        yield db

    app.dependency_overrides[get_pg_session] = override
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.cookies.set("session", get_auth().create_session_token(author))
        path = f"/history/card/{card.id}"
        result = await client.get(path)
        assert result.text.count('class="history-row"') == 50 and "FOREIGN-SECRET" not in result.text
        assert "Я" * 450 in result.text
        cursor = re.search(r'href="(\?cursor=[^"]+)"', result.text)[1]
        assert (await client.get(path + cursor)).status_code == 200
        fragment = await client.get(
            "/search/results", params={"query": "Пациент"}, headers={"HX-Request": "true"}
        )
        assert (
            path in fragment.text and "FOREIGN-SECRET" not in fragment.text and "Я" * 450 not in fragment.text
        )
        assert (await client.get("/api" + path)).status_code == 404
        (shipment,) = await flow.create_box_drafts(
            actor_id=author.id,
            from_location_id=loc.id,
            to_location_id=archive.id,
            assignments=[(box.id, courier.id)],
            command_id=uuid4(),
        )
        await flow.hand_over(shipment_id=shipment.id, actor_id=author.id)
        await flow.record_box_discrepancy(
            shipment_id=shipment.id, box_id=box.id, kind="missing_box", actor_id=recipient.id
        )
        d = await db.scalar(
            text("SELECT id FROM shipment_discrepancies WHERE shipment_id=:id"), dict(id=shipment.id)
        )
        await flow.resolve_box_discrepancy(shipment_id=shipment.id, discrepancy_id=d, actor_id=recipient.id)
        await flow.receive_box(shipment_id=shipment.id, box_id=box.id, actor_id=recipient.id, actual_count=1)
        assert (await client.get(path + cursor)).status_code == 404
        history = await client.get(f"/history/shipment/{shipment.id}")
        assert history.text.count("Коробка не поступила") == 1 and "Расхождение обработано" in history.text
        assert history.status_code == 200
        assert f"/history/box/{box.id}" not in history.text
        assert (await client.get(f"/history/box/{box.id}")).status_code == 404
        assert "Пациент Контрольный" in (await client.get(f"/shipments/{shipment.id}")).text
        box_label = f"Коробка {box.box_number}"
        items, _ = await page(db, author, "shipment", shipment.id, None)
        for action in ("Коробка принята", "Сверка с реестром"):
            matching = [item for item in items if item["action"] == action]
            assert matching and all(box_label in item["detail"] for item in matching)
            assert all(not item.get("links") for item in matching)
        assert box_label in history.text
        client.cookies.set("session", get_auth().create_session_token(admin))
        admin_history = await client.get(f"/history/shipment/{shipment.id}")
        assert f"/history/box/{box.id}" in admin_history.text
        assert (await client.get(f"/history/box/{box.id}")).text.count("Карта добавлена в коробку") == 1
