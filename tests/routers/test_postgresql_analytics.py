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
                home = await client.get("/dashboard")
                assert home.status_code == (303 if actor.role == "branch" else 200)
                if actor.role == "branch":
                    assert home.headers["location"] == "/packing"
                else:
                    assert 'href="/analytics"' not in home.text
                assert (await client.get("/analytics/storage")).status_code == 403
                storage = await client.get("/storage")
                assert storage.status_code == (200 if actor.role == "archive" else 403)
                if actor.role == "archive":
                    placement = await client.get("/placement")
                    assert placement.status_code == 200
                    assert "Отдельные карты на полках" not in placement.text
                    assert (await client.post("/placement/card", data={"card_id": str(uuid4()), "shelf_id": str(uuid4())})).status_code == 410
                    assert (await client.post("/placement/remove-card", data={"card_id": str(uuid4())})).status_code == 410
            client.cookies.set("session", get_auth().create_session_token(admin))
            page = await client.get("/analytics")
            assert page.status_code == 200
            assert (await client.get("/storage?view=table")).status_code == 200
            assert (await client.get("/analytics/storage?view=table")).status_code == 200
            assert "Передано архивом" in page.text
            for route in ("branch_archive", "branch_co", "archive_branch", "archive_co", "co_to_archive", "co_archive"):
                filtered = await client.get("/analytics", params={"route": route})
                assert filtered.status_code == 200 and f'value="{route}" selected' in filtered.text
                assert "Попыток с расхождением" in filtered.text
            assert (await client.get("/analytics?days=8")).status_code == 422
            await PostgreSQLAdminService(session).set_permission(
                co_user.id, code="dashboard_view", enabled=True, actor_id=admin.id)
            await session.commit()
            # Permission changes revoke previously issued sessions.
            client.cookies.set("session", get_auth().create_session_token(co_user))
            assert (await client.get("/analytics")).status_code == 401
            await pg_session.refresh(co_user)
            client.cookies.set("session", get_auth().create_session_token(co_user))
            home = await client.get("/dashboard")
            assert home.status_code == 200
            assert '<a href="/analytics">Аналитика</a>' in home.text.split("</header>", 1)[0]
            assert 'href="/analytics"' not in home.text.split("<main", 1)[1]
            page = await client.get("/analytics?days=30&route=branch_archive")
            assert page.status_code == 200
            assert "Принято архивом" in page.text
            assert 'href="/analytics/storage"' in page.text
            storage = await client.get("/analytics/storage?view=table")
            assert storage.status_code == 200
            assert "Хранение медицинских карт" in storage.text
            assert "Карт внутри" in storage.text
            assert (await client.get("/analytics/storage?view=map")).status_code == 200
            assert (await client.get("/storage")).status_code == 403
            assert "Передано архивом, карт" not in page.text
            await PostgreSQLAdminService(session).set_permission(
                co_user.id, code="dashboard_view", enabled=False, actor_id=admin.id)
            await session.commit()
            assert (await client.get("/analytics")).status_code == 401
            await pg_session.refresh(co_user)
            client.cookies.set("session", get_auth().create_session_token(co_user))
            assert (await client.get("/analytics")).status_code == 403
            assert 'href="/analytics"' not in (await client.get("/dashboard")).text
            await PostgreSQLAdminService(session).set_permission(
                archive_user.id, code="dashboard_view", enabled=True, actor_id=admin.id)
            await session.commit()
            await pg_session.refresh(archive_user)
            client.cookies.set("session", get_auth().create_session_token(archive_user))
            home = await client.get("/dashboard")
            assert home.status_code == 200
            assert '<a href="/analytics">Аналитика</a>' in home.text.split("</header>", 1)[0]
            assert 'href="/analytics"' not in home.text.split("<main", 1)[1]
            assert (await client.get("/analytics")).status_code == 200
    series = await movement_series(pg_session, 30, "all")
    assert len(series) == 3 and all(len(item["points"]) == 5 for item in series)
    assert all(item["total"] == sum(p["count"] for p in item["points"]) for item in series)



@pytest.mark.asyncio
async def test_storage_projection_filters_and_empty_boxes(pg_session):
    from medarchive.adapters.postgresql.models import Box, ArchiveShelf, BoxPlacement
    from medarchive.services.postgresql_dashboard_read import storage_rows, storage_detail
    _, branch, archive, _, branch_user, archive_user, _, _ = await seed_locations(pg_session)
    prefix = uuid4().hex
    shelf = ArchiveShelf(section_name=prefix,shelf_name="01",is_active=True)
    boxes = [Box(packing_mode="mixed", origin_location_id=loc.id, origin_branch_id=loc.branch_id,
                 box_number=prefix+suffix,current_location_id=loc.id,created_by=actor.id)
             for suffix,loc,actor in (("-placed",archive,archive_user),
                                      ("-empty",archive,archive_user),
                                      ("-branch",branch,branch_user))]
    pg_session.add_all([shelf,*boxes])
    await pg_session.flush()
    pg_session.add(BoxPlacement(box_id=boxes[0].id,shelf_id=shelf.id,placed_by=archive_user.id))
    await pg_session.flush()
    rows = await storage_rows(pg_session,number=prefix)
    assert len(rows)==2 and sum(r["card_count"] for r in rows)==0
    assert len(await storage_rows(pg_session,number=prefix,placement="unplaced"))==1
    assert len(await storage_rows(pg_session,section=prefix,shelf="01"))==1
    assert await storage_detail(pg_session,boxes[2].id) is None
    detail = await storage_detail(pg_session,boxes[0].id)
    assert detail["cards"]==[] and detail["box"]["section_name"]==prefix



@pytest.mark.asyncio
async def test_context_history_scope(pg_session):
    from datetime import date
    from medarchive.adapters.postgresql.models import Card, DomainEvent
    if await pg_session.scalar(text("SELECT version_num FROM alembic_version")) == "0024i_archive_repack":
        pytest.skip("Target context history runs on committed target schema")
    branch, branch_loc, archive_loc, _, branch_user, archive_user, co_user, _ = await seed_locations(pg_session)
    card = Card(service_year=2024, card_number=uuid4().hex, full_name="Synthetic history patient",
                date_of_birth=date(1980,1,1), origin_branch_id=branch.id,
                current_location_id=archive_loc.id, status="active")
    pg_session.add(card)
    await pg_session.flush()
    pg_session.add(DomainEvent(aggregate_type="card",aggregate_id=card.id,
        event_type="card.corrected",actor_user_id=archive_user.id,
        payload={"actor_name":"Historical actor","reason":"Synthetic correction"}))
    await pg_session.flush()
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"],
                            postgres_enabled=True, auth_backend="postgresql",
                            secret_key="history-test-secret"))
    conn = await pg_session.connection()
    async with AsyncSession(bind=conn,expire_on_commit=False,join_transaction_mode="create_savepoint") as session:
        async def override():
            yield session
        app.dependency_overrides[get_pg_session] = override
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
            admin = User(username=uuid4().hex, password_hash="x", full_name="Admin", role="admin", is_active=True)
            session.add(admin)
            await session.flush()
            for actor in (branch_user,co_user,archive_user):
                client.cookies.set("session",get_auth().create_session_token(actor))
                assert (await client.get(f"/history/card/{card.id}")).status_code == 403
                await PostgreSQLAdminService(session).set_permission(actor.id, code="history_view", enabled=True, actor_id=admin.id)
            for actor in (branch_user,co_user):
                client.cookies.set("session",get_auth().create_session_token(actor))
                assert (await client.get(f"/history/card/{card.id}")).status_code == 404
            client.cookies.set("session",get_auth().create_session_token(archive_user))
            result = await client.get(f"/history/card/{card.id}")
            assert result.status_code == 200
            assert "Historical actor" in result.text and "Synthetic correction" in result.text
            landing = await client.get("/history")
            assert landing.status_code == 200
            assert "Synthetic history patient" not in landing.text



@pytest.mark.asyncio
async def test_analytics_queue_totals_match_detail(pg_session):
    from medarchive.services.postgresql_dashboard_read import queue_summary, queue_detail
    if await pg_session.scalar(text("SELECT version_num FROM alembic_version")) == "0024i_archive_repack":
        pytest.skip("Target analytics test runs on committed target schema")
    summary = await queue_summary(pg_session)
    for key, count in summary.items():
        total, rows = await queue_detail(pg_session,key)
        assert total == count
        assert len(rows) == min(total,50)
    with pytest.raises(ValueError):
        await queue_detail(pg_session,"unknown")


@pytest.mark.asyncio
async def test_protected_permission_command(pg_session):
    from medarchive.adapters.postgresql.models import User
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_set_permission(uuid,uuid,text,boolean)') IS NOT NULL")):
        pytest.skip("Protected command runs on committed target schema")
    _, _, _, _, branch_user, archive_user, co_user, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Synthetic admin",
                 role="admin", is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    aid, uid, bid = admin.id, co_user.id, branch_user.id
    version = co_user.session_version
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.users,public.user_permissions,public.admin_security_audit TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT, UPDATE, DELETE ON public.users,public.user_permissions,public.admin_security_audit FROM medarchive_runtime"))
    await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
    try:
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.user_permissions','INSERT')"))
        ledger = await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_set_permission_command(uuid,uuid,text,boolean,uuid,uuid)') IS NOT NULL"))
        if ledger:
            assert not await pg_session.scalar(text("SELECT has_function_privilege(current_user,'public.medarchive_set_permission(uuid,uuid,text,boolean)','EXECUTE')"))
            sql = text("SELECT public.medarchive_set_permission_command(:a,:u,'dashboard_view',:enabled,:command,:correlation)->>'result_code'")
        else:
            sql = text("SELECT public.medarchive_set_permission(:a,:u,'dashboard_view',:enabled)")
        async def invoke(a,u,enabled,command=None):
            params = {"a":a,"u":u,"enabled":enabled}
            if ledger:
                params.update(command=command or uuid4(), correlation=uuid4())
            return await pg_session.scalar(sql,params)
        success = "success" if ledger else "ok"
        assert await invoke(bid,uid,True) == ("scope" if ledger else "forbidden")
        assert await invoke(aid,aid,True) == "self"
        assert await invoke(aid,bid,True) == "dashboard_role"
        grant_key = uuid4()
        assert await invoke(aid,uid,True,grant_key) == success
        assert await invoke(aid,uid,True,grant_key) == success
        assert await pg_session.scalar(text("SELECT session_version FROM public.users WHERE id=:id"),{"id":uid}) == version+1
        assert await invoke(aid,uid,False) == success
        assert await pg_session.scalar(text("SELECT session_version FROM public.users WHERE id=:id"),{"id":uid}) == version+2
        assert await pg_session.scalar(text("SELECT count(*) FROM public.admin_security_audit WHERE target_user_id=:id AND event_type IN ('admin.permission_granted','admin.permission_revoked')"),{"id":uid}) == 2
    finally:
        await pg_session.execute(text("RESET ROLE"))
