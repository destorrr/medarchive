"""Central-office archive request creation integration test."""

import os
import uuid
from datetime import date

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    ArchiveRequest,
    Branch,
    Card,
    Location,
    User,
)
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_database, get_pg_session
from medarchive.main import create_app


DATABASE_URL = os.getenv("MEDARCHIVE_DATABASE_URL")


@pytest.mark.asyncio
async def test_postgresql_central_office_creates_archive_card_request():
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    app = create_app(
        Config(
            database_url=DATABASE_URL,
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="postgres-central-request-integration-secret",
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
    branch = Branch(
        id=uuid.uuid4(),
        code=f"RQ-{uuid.uuid4().hex[:10]}",
        name="Request Origin Branch",
        is_active=True,
    )
    archive = Location(
        id=uuid.uuid4(), kind="archive", branch_id=None,
        name="Request Archive", is_active=True,
    )
    central_location = Location(
        id=uuid.uuid4(), kind="central_office", branch_id=None,
        name="Central UI", is_active=True,
    )
    actor = User(
        id=uuid.uuid4(),
        username=f"central-request-{uuid.uuid4().hex[:10]}",
        password_hash="test-only-hash",
        full_name="Central Request Operator",
        role="central_office",
        branch_id=None,
        is_active=True,
    )
    archive_actor = User(
        id=uuid.uuid4(),
        username=f"archive-request-{uuid.uuid4().hex[:10]}",
        password_hash="test-only-hash",
        full_name="Archive Request Operator",
        role="archive",
        branch_id=None,
        is_active=True,
    )
    card = Card(
        id=uuid.uuid4(),
        card_number=f"REQ-{uuid.uuid4().hex[:10]}",
        full_name="Request Test Patient",
        date_of_birth=date(1979, 8, 16),
        origin_branch_id=branch.id,
        current_location_id=archive.id,
        current_shipment_id=None,
        status="active",
        custody_status="available",
    )
    try:
        async with session.begin():
            session.add_all([branch, archive, central_location, actor, archive_actor])
            await session.flush()
            session.add(card)

        token = get_auth().create_session_token(actor)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("session", token)
            search = await client.get(
                "/requests/new",
                params={"query": card.card_number},
            )
            assert search.status_code == 200
            assert card.card_number in search.text
            assert "central-request-search-form" in search.text
            assert "central-request-results-form" in search.text
            assert "Создать заявки на выбранные карты" in search.text
            assert 'href="/central/custody"' in search.text
            cards_workspace = await client.get("/search")
            assert cards_workspace.status_code == 200
            assert 'href="/history"' in cards_workspace.text

            client.cookies.set("session", token)
            created = await client.post(
                "/requests/create",
                data={"card_ids": str(card.id)},
            )
            assert created.status_code == 303

            # An active request removes the card from the Central Office search results.
            client.cookies.set("session", token)
            duplicate_search = await client.get(
                "/requests/new", params={"query": card.card_number}
            )
            assert duplicate_search.status_code == 200
            assert f'value="{card.id}"' not in duplicate_search.text
            assert "central-request-empty" in duplicate_search.text
            assert "Доступные карты не найдены" in duplicate_search.text
            assert "По этому запросу нет карт, доступных для новой заявки." in duplicate_search.text

            client.cookies.set("session", get_auth().create_session_token(archive_actor))
            archive_queue = await client.get("/requests")
            assert archive_queue.status_code == 200
            assert card.card_number in archive_queue.text
            assert "archive-request-header" in archive_queue.text
            assert "archive-request-table" in archive_queue.text
            assert "archive-request-fulfillment-form" in archive_queue.text
            assert "archive-request-not-found-form" in archive_queue.text
            assert "Ожидает выдачи" in archive_queue.text
            assert "Передать выбранные карты в ЦО без коробки" in archive_queue.text

            client.cookies.set("session", token)
            central_receive = await client.get("/central/receive")
            client.cookies.set("session", token)
            central_packing = await client.get("/central/packing")
            client.cookies.set("session", token)
            central_transfer = await client.get("/central/transfer")
            client.cookies.set("session", token)
            central_custody = await client.get("/central/custody")
            assert central_receive.status_code == 200
            assert "Приёмка отправлений в ЦО" in central_receive.text
            assert central_packing.status_code == 200
            assert "Отправка коробок из ЦО в архив" in central_packing.text
            assert central_transfer.status_code == 200
            assert "Отправка из центрального офиса" in central_transfer.text
            # The archive-issued card is still in the request workflow; no dispatchable
            # central-office stock exists yet, so the page must show its empty state.
            assert "central-dispatch-empty" in central_transfer.text
            assert "Нет состава, готового к отправке" in central_transfer.text
            assert 'action="/central/transfer/confirm"' not in central_transfer.text
            assert central_custody.status_code == 200
            assert "Реестр карт на балансе ЦО" in central_custody.text
            for page in (central_receive, central_packing, central_transfer, central_custody):
                assert 'href="/central/custody"' in page.text
            assert "Статус хранения" in central_custody.text
            assert "Нет карт по выбранному фильтру." in central_custody.text

            # Archive staff may fulfil requests, but cannot create them on behalf of CO.
            client.cookies.set("session", get_auth().create_session_token(archive_actor))
            forbidden_search = await client.get("/requests/new", params={"query": card.card_number})
            forbidden_create = await client.post(
                "/requests/create", data={"card_ids": str(card.id)}
            )
            assert forbidden_search.status_code == 403
            assert forbidden_create.status_code == 403

            # Conversely, CO cannot access the archive fulfilment queue or dispatch endpoint.
            client.cookies.set("session", token)
            forbidden_queue = await client.get("/requests")
            forbidden_fulfilment = await client.post(
                "/requests/fulfill",
                data={"card_ids": str(card.id), "courier_id": str(uuid.uuid4())},
            )
            assert forbidden_queue.status_code == 403
            assert forbidden_fulfilment.status_code == 403

        request_row = await session.scalar(
            select(ArchiveRequest).where(ArchiveRequest.card_id == card.id)
        )
        assert request_row is not None
        assert request_row.status == "new"
        assert request_row.requested_by == actor.id
    finally:
        app.dependency_overrides.clear()
        await session.rollback()
        await outer_transaction.rollback()
        await session.close()
        await connection.close()
        await database.close()
