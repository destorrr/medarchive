"""End-to-end PostgreSQL branch packing and QR intake tests."""

import json
from datetime import date
import os
import re
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    Box,
    BoxCardMembership,
    BoxCycle,
    Branch,
    DomainEvent,
    Card,
    Location,
    User,
)
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_database, get_pg_session
from medarchive.main import create_app
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


DATABASE_URL = os.getenv("MEDARCHIVE_DATABASE_URL")

@pytest.mark.asyncio
async def test_postgresql_branch_packing_registers_qr_and_preserves_membership_history():
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    app = create_app(
        Config(
            database_url=DATABASE_URL,
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="postgres-packing-integration-secret",
        )
    )
    database = await get_pg_database()
    connection = await database.engine.connect()
    outer_transaction = await connection.begin()
    session = AsyncSession(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    async def session_override():
        yield session

    app.dependency_overrides[get_pg_session] = session_override
    branch_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    branch = Branch(
        id=branch_id,
        code=f"QR-{uuid.uuid4().hex[:10]}",
        name="QR Integration Branch",
        is_active=True,
    )
    location = Location(
        id=uuid.uuid4(),
        kind="branch",
        branch_id=branch_id,
        name=branch.name,
        is_active=True,
    )
    actor = User(
        id=actor_id,
        username=f"packing-{uuid.uuid4().hex[:12]}",
        password_hash="test-only-hash",
        full_name="Packing Integration",
        role="branch",
        branch_id=branch_id,
        is_active=True,
    )
    box_id = None
    card_id = None
    try:
        async with session.begin():
            session.add_all([branch, location, actor])

        token = get_auth().create_session_token(actor)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("session", token)
            created = await client.post("/packing/new-box", data={"service_year": 2024})
            assert created.status_code == 303
            box_id = uuid.UUID(parse_qs(urlparse(created.headers["location"]).query)["box_id"][0])

            register = f"/boxes/{box_id}/register"
            assert "Всего карт — 0" in (await client.get(register)).text
            # The printable label is reproducible and contains no patient data.
            client.cookies.set("session", token)
            label = await client.get(f"/boxes/{box_id}/label")
            assert label.status_code == 200
            assert "QR-этикетка" not in label.text
            assert "MEDARCHIVE:BOX:" not in label.text and "<img" not in label.text
            assert "data:image/" not in label.text

            # A user without an operational role cannot access box labels.
            viewer = User(
                id=uuid.uuid4(),
                username=f"viewer-{uuid.uuid4().hex[:10]}",
                password_hash="test-only-hash",
                full_name="Read Only Viewer",
                role="viewer",
                branch_id=None,
                is_active=True,
            )
            session.add(viewer)
            await session.flush()
            viewer_token = get_auth().create_session_token(viewer)
            client.cookies.set("session", viewer_token)
            forbidden_label = await client.get(f"/boxes/{box_id}/label")
            assert forbidden_label.status_code == 403
            assert (await client.get(register)).status_code == 403

            qr = {
                "version": 1,
                "card_number": f"MED-{uuid.uuid4().hex[:12]}",
                "full_name": "Тестовый Пациент",
                "birth_date": "1985-04-23",
                "phone": "+79990000000",
            }
            client.cookies.set("session", token)
            scanned = await client.post(
                "/packing/scan-card",
                data={"box_id": str(box_id), "qr_payload": json.dumps(qr, ensure_ascii=False)},
            )
            assert scanned.status_code == 303, scanned.text

            card = await session.scalar(
                select(Card).where(Card.card_number == qr["card_number"])
            )
            assert card is not None
            card_id = card.id
            assert card.full_name == qr["full_name"]
            assert str(card.date_of_birth) == qr["birth_date"]
            assert card.origin_branch_id == branch_id
            assert card.current_location_id == location.id
            membership = await session.scalar(
                select(BoxCardMembership).where(
                    BoxCardMembership.card_id == card.id,
                    BoxCardMembership.removed_at.is_(None),
                )
            )
            assert membership is not None

            client.cookies.set("session", token)
            printed = await client.get(register)
            assert "Всего карт — 1" in printed.text and qr["full_name"] in printed.text
            assert "MEDARCHIVE:BOX:" not in printed.text and "<img" not in printed.text
            assert qr["birth_date"] not in printed.text and qr["full_name"] not in label.text
            # Re-scanning into the same box is a neutral success, not a new membership.
            client.cookies.set("session", token)
            duplicate = await client.post(
                "/packing/scan-card",
                data={"box_id": str(box_id), "qr_payload": json.dumps(qr, ensure_ascii=False)},
            )
            assert duplicate.status_code == 303
            assert len((await session.scalars(select(BoxCardMembership).where(
                BoxCardMembership.card_id == card_id
            ))).all()) == 1

            client.cookies.set("session", token)
            removed = await client.post(
                "/packing/remove-card",
                data={"box_id": str(box_id), "card_id": str(card_id)},
            )
            assert removed.status_code == 303
            client.cookies.set("session", token)
            refreshed = await client.get(register + "?print=1")
            assert "Всего карт — 0" in refreshed.text and qr["full_name"] not in refreshed.text

            membership = await session.scalar(
                select(BoxCardMembership).where(
                    BoxCardMembership.card_id == card_id
                )
            )
            assert membership is not None
            await session.refresh(membership)
            assert membership.removed_at is not None
            card = await session.get(Card, card_id)
            assert card is not None
            assert card.current_location_id == location.id
            assert card.origin_branch_id == branch_id

            # Reuse the same empty box: the next scan creates a direct membership,
            # while the previous membership remains in the audit history.
            client.cookies.set("session", token)
            reused = await client.post(
                "/packing/scan-card",
                data={"box_id": str(box_id), "qr_payload": json.dumps(qr, ensure_ascii=False)},
            )
            assert reused.status_code == 303
            cycles = list((await session.scalars(
                select(BoxCycle).where(BoxCycle.box_id == box_id).order_by(BoxCycle.cycle_number)
            )).all())
            assert cycles == []
            memberships = list((await session.scalars(
                select(BoxCardMembership)
                .where(BoxCardMembership.card_id == card_id)
                .order_by(BoxCardMembership.added_at)
            )).all())
            assert len(memberships) == 2
            assert memberships[0].removed_at is not None
            assert memberships[1].removed_at is None
            assert all(m.box_id == box_id and m.box_cycle_id is None for m in memberships)

            # Remove the card again; only then is the box eligible for write-off.
            client.cookies.set("session", token)
            removed_again = await client.post(
                "/packing/remove-card",
                data={"box_id": str(box_id), "card_id": str(card_id)},
            )
            assert removed_again.status_code == 303
            written_off = await client.post(
                "/packing/write-off-box", data={"box_id": str(box_id)}
            )
            assert written_off.status_code == 303
            box = await session.get(Box, box_id)
            assert box is not None and box.status == "written_off"
            event = await session.scalar(select(DomainEvent).where(
                DomainEvent.event_type == "box.written_off",
                DomainEvent.aggregate_id == box_id,
            ))
            assert event is not None

            assert (await client.get("/cards/register")).status_code == 404
            standalone_qr = {**qr, "card_number": f"SO-{uuid.uuid4().hex[:12]}"}
            for endpoint in ("qr", "manual"):
                response = await client.post("/cards/register/" + endpoint, data={
                    **standalone_qr, "qr_payload": json.dumps(standalone_qr)})
                assert response.status_code == 404
            assert await session.scalar(select(Card.id).where(Card.card_number == standalone_qr["card_number"])) is None
            standalone = card
            standalone_qr = qr

            manual_box = await client.post("/packing/new-box", data={"service_year": 2024})
            manual_box_id = parse_qs(urlparse(manual_box.headers["location"]).query)["box_id"][0]
            for term in (standalone_qr["card_number"], "тестовый пациент", "+7 (999) 000-00-00"):
                lookup = await client.post("/packing/lookup", data={
                    "box_id": manual_box_id, "query": term,
                })
                assert lookup.status_code == 200
                assert standalone_qr["card_number"] in lookup.text
            standalone_id = standalone.id
            added = await client.post("/packing/add-existing", data={
                "box_id": manual_box_id, "card_id": str(standalone_id),
            })
            assert added.status_code == 303
            assert await session.scalar(select(BoxCardMembership.id).where(
                BoxCardMembership.card_id == standalone_id,
                BoxCardMembership.removed_at.is_(None),
            )) is not None
            repeated = await client.post("/packing/add-existing", data={
                "box_id": manual_box_id, "card_id": str(standalone_id),
            })
            assert repeated.status_code == 200
            assert len((await session.scalars(select(BoxCardMembership).where(
                BoxCardMembership.card_id == standalone_id, BoxCardMembership.removed_at.is_(None)
            ))).all()) == 1

            manual = {"box_id": manual_box_id, "card_number": f"MAN-{uuid.uuid4().hex[:12]}",
                      "full_name": qr["full_name"], "birth_date": "1985-04-23"}
            review = await client.post("/packing/manual-card", data=manual)
            assert review.status_code == 200
            assert qr["card_number"] in review.text
            assert await session.scalar(select(Card.id).where(Card.card_number == manual["card_number"])) is None
            accepted = await client.post("/packing/manual-card", data={**manual, "confirmed": "true"})
            assert accepted.status_code == 303
            manual_card = await session.scalar(select(Card).where(Card.card_number == manual["card_number"]))
            assert manual_card is not None and manual_card.phone is None
            assert await session.scalar(select(BoxCardMembership.id).where(
                BoxCardMembership.card_id == manual_card.id, BoxCardMembership.removed_at.is_(None)
            )) is not None
            duplicate_manual = await client.post("/packing/manual-card", data={**manual, "confirmed": "true"})
            assert duplicate_manual.status_code == 303
            assert len((await session.scalars(select(BoxCardMembership.id).where(
                BoxCardMembership.card_id == manual_card.id))).all()) == 1
            rejected = {**manual, "box_id": str(box_id), "card_number": f"FAIL-{uuid.uuid4().hex[:12]}"}
            response = await client.post("/packing/manual-card", data={**rejected, "confirmed": "true"})
            assert response.status_code == 200
            assert await session.scalar(select(Card.id).where(Card.card_number == rejected["card_number"])) is None

            # Two available physical cards share the same QR. Never pick the first.
            await client.post("/packing/remove-card", data={"box_id": manual_box_id, "card_id": str(card_id)})
            new = await client.post("/packing/new-box", data={"service_year": 2025})
            new_id = parse_qs(urlparse(new.headers["location"]).query)["box_id"][0]
            payload = json.dumps(qr)
            assert (await client.post("/packing/scan-card", data={"box_id": new_id, "qr_payload": payload})).status_code == 303
            second_id = await session.scalar(select(Card.id).where(
                Card.card_number == qr["card_number"], Card.service_year == 2025))
            await client.post("/packing/remove-card", data={"box_id": new_id, "card_id": str(second_id)})
            mixed = await client.post("/packing/new-box", data={"packing_mode": "mixed"})
            target = parse_qs(urlparse(mixed.headers["location"]).query)["box_id"][0]
            choices = await client.post("/packing/resolve-qr", data={"box_id": target, "qr_payload": payload})
            assert choices.status_code == 200 and choices.text.count('name="card_id"') == 2
            assert all(str(field) in choices.text for field in (card_id, second_id, 2024, 2025, location.name))
            assert not await session.scalar(select(BoxCardMembership.id).where(BoxCardMembership.box_id == uuid.UUID(target)))
            assert (await client.post("/packing/add-existing", data={"box_id": target, "card_id": str(second_id)})).status_code == 303
            assert await session.scalar(select(BoxCardMembership.card_id).where(
                BoxCardMembership.box_id == uuid.UUID(target))) == second_id

    finally:
        app.dependency_overrides.clear()
        await session.rollback()
        await outer_transaction.rollback()
        await session.close()
        await connection.close()
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("role,action", [
    ("archive", "/placement/add-card"),
    ("central_office", "/central/packing/add-card"),
])
async def test_ambiguous_qr_requires_scoped_uuid_choice(pg_session, role, action):
    branch, _, archive, central, _, archivist, clerk, _ = await seed_locations(pg_session)
    user, location, other = (archivist, archive, central) if role == "archive" else (clerk, central, archive)
    cards = [Card(service_year=year, card_number="P01", full_name="Synthetic QR",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id, current_location_id=loc.id)
             for year, loc in [(2022, location), (2023, location), (2024, other)]]
    pg_session.add_all(cards)
    await pg_session.flush()
    app = create_app(Config(database_url=DATABASE_URL, postgres_enabled=True,
                            auth_backend="postgresql", secret_key="packing-qr-integration-secret"))
    async with AsyncSession(bind=await pg_session.connection(), expire_on_commit=False,
                            join_transaction_mode="create_savepoint") as session:
        async def override():
            await session.execute(text("SET LOCAL ROLE medarchive_runtime"))
            yield session

        app.dependency_overrides[get_pg_session] = override
        await session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        box = await PostgreSQLShipmentWorkflow(session).create_box(location_id=location.id, actor_id=user.id)
        payload = json.dumps(dict(version=1, card_number="P01", full_name="Synthetic QR",
                                  birth_date="1980-01-01", phone="000"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            client.cookies.set("session", get_auth().create_session_token(user))
            choices = await client.post("/packing/resolve-qr", data={"box_id": str(box.id), "qr_payload": payload})
            selected = {"box_id": str(box.id), "card_id": str(cards[1].id)}
            if role == "archive":
                assert choices.status_code == 403
                detail = f"/storage?box_id={box.id}"
                for path in ("/placement", f"/placement?selected_box={box.id}"):
                    placement = await client.get(path)
                    assert placement.status_code == 200
                    assert f'href="{detail}"' in placement.text
                    assert 'name="qr_payload"' not in placement.text
                    assert f'action="{action}"' not in placement.text
                    assert str(cards[2].id) not in placement.text

                manual = await client.get(detail)
                assert manual.status_code == 200
                assert 'name="qr_payload"' not in manual.text
                assert str(cards[2].id) not in manual.text
                # Check the choices in the add form itself, not UUIDs in other controls.
                forms = re.findall(rf'<form [^>]*action="{action}"[^>]*>(.*?)</form>', manual.text, re.S)
                assert len(forms) == 1
                form = forms[0]
                assert f'name="box_id" value="{box.id}"' in form
                assert 'name="return_storage" value="true"' in form
                options = re.search(r'<select name="card_id"[^>]*>(.*?)</select>', form, re.S)
                assert options
                values = re.findall(r'<option value="([^"]+)">([^<]+)</option>', options[1])
                assert sorted(values) == sorted(
                    (str(card.id), f"P01 · Synthetic QR · {card.service_year} · {branch.name}")
                    for card in cards[:2]
                )
                command = re.search(r'name="command_id" value="([^"]+)"', form)
                assert command
                selected.update(command_id=str(uuid.UUID(command[1])), return_storage="true")
            else:
                assert choices.status_code == 200 and choices.text.count(f'action="{action}"') == 2
                assert all(str(field) in choices.text for field in
                           (cards[0].id, cards[1].id, 2022, 2023, branch.name, location.name))
                assert str(cards[2].id) not in choices.text
            members = select(BoxCardMembership.card_id).where(BoxCardMembership.box_id == box.id)
            assert not await session.scalar(members)
            result = await client.post(action, data=selected)
            assert result.status_code == 303
            assert list(await session.scalars(members)) == [cards[1].id]
            if role == "archive":
                assert result.headers["location"].startswith(detail + "&message=")
                # The server must reject a forged foreign UUID even with a valid archive session.
                forged = dict(selected, card_id=str(cards[2].id), command_id=str(uuid.uuid4()))
                denied = await client.post(action, data=forged)
                assert denied.status_code == 303
                assert denied.headers["location"].startswith(detail + "&error=")
                client.cookies.set("session", get_auth().create_session_token(clerk))
                unauthorized = dict(selected, card_id=str(cards[0].id), command_id=str(uuid.uuid4()))
                assert (await client.post(action, data=unauthorized)).status_code == 403
                assert list(await session.scalars(members)) == [cards[1].id]
