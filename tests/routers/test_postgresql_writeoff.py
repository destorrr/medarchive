"""HTTP registration and role-specific writeoff page on active target schema."""
import os
from datetime import date
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_session
from medarchive.main import create_app
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_writeoff_http_role_actions(pg_session):
    if await pg_session.scalar(text("SELECT version_num FROM alembic_version")) == "0024i_archive_repack":
        pytest.skip("Target HTTP test runs in active schema CI step")
    branch, _, _, central, branch_user, archivist, requester, _ = await seed_locations(pg_session)
    name = "Writeoff " + uuid4().hex
    card = Card(service_year=2024, card_number=uuid4().hex, full_name=name, date_of_birth=date(1980, 1, 1),
                origin_branch_id=branch.id, current_location_id=central.id,
                status="active", custody_status="available")
    pg_session.add(card)
    await pg_session.flush()
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
                            postgres_enabled=True, auth_backend="postgresql",
                            secret_key="writeoff-http-test-secret"))
    # Route commits release a savepoint, not the test's outer transaction.
    from sqlalchemy.ext.asyncio import AsyncSession
    conn = await pg_session.connection()
    async with AsyncSession(bind=conn, expire_on_commit=False,
                            join_transaction_mode="create_savepoint") as session:
        async def override():
            yield session
        app.dependency_overrides[get_pg_session] = override
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            client.cookies.set("session", get_auth().create_session_token(branch_user))
            assert (await client.get("/writeoff")).status_code == 403
            client.cookies.set("session", get_auth().create_session_token(requester))
            page = await client.get("/writeoff", params={"query": name})
            assert page.status_code == 200 and card.card_number in page.text
            response = await client.post("/writeoff/submit", data={
                "card_id": str(card.id), "reason_code": "lost"})
            assert response.status_code == 303 and "message=" in response.headers["location"]
            rid = await session.scalar(text("SELECT id FROM card_writeoff_requests WHERE card_id=:card"),
                                       {"card": card.id})
            client.cookies.set("session", get_auth().create_session_token(archivist))
            page = await client.get("/writeoff")
            assert page.status_code == 200 and "Начать обработку" in page.text
            response = await client.post("/writeoff/start", data={"request_id": str(rid)})
            assert response.status_code == 303 and "message=" in response.headers["location"]
            page = await client.get("/writeoff")
            assert "Выполнить списание" not in page.text
            response = await client.post("/writeoff/reject", data={
                "request_id": str(rid), "reason_code": "basis_not_confirmed"})
            assert response.status_code == 303 and "message=" in response.headers["location"]
            client.cookies.set("session", get_auth().create_session_token(requester))
            page = await client.get("/writeoff")
            assert "Основание не подтверждено" in page.text
