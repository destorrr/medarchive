"""I09 target analytics role and filter regression."""
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import User
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_session
from medarchive.main import create_app
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_dashboard_read import movement_series
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_analytics_role_grant_and_filters(pg_session):
    if await pg_session.scalar(text("SELECT version_num FROM alembic_version")) == "0024i_archive_repack":
        pytest.skip("Target analytics test runs on committed target schema")
    _, _, _, _, branch_user, archive_user, co_user, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Admin",
                 role="admin", is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
                            postgres_enabled=True, auth_backend="postgresql",
                            secret_key="analytics-test-secret"))
    conn = await pg_session.connection()
    async with AsyncSession(bind=conn, expire_on_commit=False,
                            join_transaction_mode="create_savepoint") as session:
        async def override():
            yield session
        app.dependency_overrides[get_pg_session] = override
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            for actor in (branch_user, archive_user, co_user):
                client.cookies.set("session", get_auth().create_session_token(actor))
                assert (await client.get("/analytics")).status_code == 403
                assert (await client.get("/dashboard")).status_code == 200
            client.cookies.set("session", get_auth().create_session_token(admin))
            page = await client.get("/analytics")
            assert page.status_code == 200
            assert "Передано архивом" in page.text
            assert (await client.get("/analytics?days=8")).status_code == 422
            await PostgreSQLAdminService(session).set_permission(
                co_user.id, code="dashboard_view", enabled=True, actor_id=admin.id)
            await session.commit()
            # Permission changes revoke previously issued sessions.
            client.cookies.set("session", get_auth().create_session_token(co_user))
            assert (await client.get("/analytics")).status_code == 401
            await pg_session.refresh(co_user)
            client.cookies.set("session", get_auth().create_session_token(co_user))
            page = await client.get("/analytics?days=30&route=branch_archive")
            assert page.status_code == 200
            assert "Принято архивом" in page.text
            assert "Передано архивом, карт" not in page.text
            await PostgreSQLAdminService(session).set_permission(
                co_user.id, code="dashboard_view", enabled=False, actor_id=admin.id)
            await session.commit()
            assert (await client.get("/analytics")).status_code == 401
            await pg_session.refresh(co_user)
            client.cookies.set("session", get_auth().create_session_token(co_user))
            assert (await client.get("/analytics")).status_code == 403
    series = await movement_series(pg_session, 30, "all")
    assert len(series) == 3 and all(len(item["points"]) == 5 for item in series)
    assert all(item["total"] == sum(p["count"] for p in item["points"]) for item in series)
