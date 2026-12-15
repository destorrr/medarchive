"""Q15 at the SQL boundary and through the real HTTP form decoder."""
import os
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_session
from medarchive.main import create_app
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from medarchive.services.service_year import CALENDAR_SQL, calendar
from medarchive.domain.service_calendar_v1 import ORGANIZATION_TIMEZONE
from tests.adapters.test_postgresql_protected_intake import fixture, qr
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations
from tests.test_q15_year import BAD


@pytest.mark.asyncio
async def test_sql_year(pg_session):
    db = pg_session
    assert ORGANIZATION_TIMEZONE == "Asia/Krasnoyarsk"
    for zone in ("Pacific/Kiritimati", "America/Los_Angeles", "UTC"):
        await db.execute(text(f"SET LOCAL TIME ZONE '{zone}'"))
        for instant, expected in (("2030-12-31 16:59:59+00", 2030), ("2030-12-31 17:00:00+00", 2031)):
            sql = CALENDAR_SQL.replace("statement_timestamp()", f"timestamptz '{instant}'")
            row = (await db.execute(text(sql), {"zone": ORGANIZATION_TIMEZONE})).one()
            assert row.year == expected
            if expected == 2030:
                assert row.remaining_ms == 1000
    current = (await calendar(db)).year
    assert (await db.execute(text("""
        SELECT medarchive_year_limit('2030-12-31 16:59:59+00'),
               medarchive_year_limit('2030-12-31 17:00:00+00'), medarchive_year_limit()
    """))).one() == (2030, 2031, current)
    actor, loc, box, _, _, admin, *_ = await fixture(db)
    args = dict(actor_id=actor.id, box_id=box.id)
    flow = PostgreSQLShipmentWorkflow(db)
    intake = PostgreSQLCardIntakeService(db)

    async def reject(year):
        for sql, code in [
            ("medarchive_pack_command(:actor,:loc,NULL,'{}','create',false,:key,:key,:year)", "year"),
            ("medarchive_box_year_command(:actor,:box,:year,:reason,:key,:key)", "invalid"),
        ]:
            result = await db.scalar(text("SELECT " + sql), dict(
                actor=actor.id, loc=loc.id, box=box.id, key=uuid4(), year=year, reason=reason))
            assert result["result_code"] == code

    reason = None
    for value in (2, 1899, current + 1, 9999):
        await reject(value)
    await flow.change_box_year(**args, service_year=1900)
    for number in ("Q15-A", "Q15-B"):
        card, created = await intake.register_from_qr(**args, payload=qr(card_number=number))
        assert created and card.service_year == 1900
    await PostgreSQLAdminService(db).set_permission(actor.id, code="card_correct", enabled=True, actor_id=admin.id)
    reason = "Q15"
    for value in (1899, current + 1):
        await reject(value)
    assert await db.scalar(text("SELECT count(*) FROM cards WHERE service_year=1900")) == 2
    assert not await db.scalar(text("SELECT count(*) FROM domain_events WHERE event_type='card.service_year_corrected'"))
    key = uuid4()
    for _ in range(2):
        assert (await flow.change_box_year(**args, service_year=current, reason=reason, command_id=key))["cards"] == 2
    reused = await db.scalar(text("SELECT medarchive_box_year_command(:actor,:box,1901,'Q15',:key,:key)"),
                             dict(actor=actor.id, box=box.id, key=key))
    assert reused["result_code"] == "idempotency_key_reused"
    assert await db.scalar(text("SELECT count(*) FROM domain_events WHERE payload->>'command_id'=:id"),
                           {"id": str(key)}) == 3
    await db.execute(text("RESET ROLE"))
    assert await db.scalar(text("SELECT count(*) FROM command_ledger WHERE command_type='box.year'")) == 2
    for table in ("cards", "boxes"):
        for year in (1899, current + 1):
            with pytest.raises(DBAPIError) as err:
                async with db.begin_nested():
                    await db.execute(text(f"UPDATE {table} SET service_year=:year"), {"year": year})
            assert err.value.orig.sqlstate == "23514"
    for sql in [
        """INSERT INTO cards(card_number,full_name,date_of_birth,origin_branch_id,current_location_id,service_year)
           SELECT 'Q15-import',full_name,date_of_birth,origin_branch_id,current_location_id,:year FROM cards LIMIT 1""",
        """INSERT INTO boxes(box_number,current_location_id,created_by,origin_location_id,
                             origin_branch_id,packing_mode,service_year)
           SELECT 'BX-990019',current_location_id,created_by,origin_location_id,origin_branch_id,packing_mode,:year
           FROM boxes LIMIT 1""",
    ]:
        with pytest.raises(DBAPIError) as err:
            async with db.begin_nested():
                await db.execute(text(sql), {"year": current + 1})
        assert err.value.orig.sqlstate == "23514" and "Invalid service year" in str(err.value.orig)
    assert await db.scalar(text("SELECT count(*) FROM cards WHERE service_year=:year"), {"year": current}) == 2


@pytest.mark.asyncio
async def test_http_year(pg_session):
    actor, loc, _, _, _, admin, *_ = await fixture(pg_session)
    await PostgreSQLAdminService(pg_session).set_permission(actor.id, code="card_correct", enabled=True, actor_id=admin.id)
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"], postgres_enabled=True,
                            auth_backend="postgresql", secret_key="synthetic-q15-integration-secret"))

    async def override():
        async with AsyncSession(bind=await pg_session.connection(), expire_on_commit=False,
                                join_transaction_mode="create_savepoint") as session:
            yield session

    app.dependency_overrides[get_pg_session] = override
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.cookies.set("session", get_auth().create_session_token(actor))
        current = (await client.get("/packing", headers={"X-Packing-Calendar": "1"})).json()["year"]
        create, change = "/packing/new-box", "/packing/year"
        response = await client.post(create, data={"service_year": "1900"})
        assert response.status_code == 303
        bid = parse_qs(urlparse(response.headers["location"]).query)["box_id"][0]
        base = {"box_id": bid}
        for path, fields in [(create, {}), (change, base)]:
            for bad in BAD + [str(current + 1), ["2", "1900"], None]:
                data = dict(fields, command_id=str(uuid4()))
                if bad is not None:
                    data["service_year"] = bad
                r = await client.post(path, data=data)
                assert r.status_code == 200 and f"четыре цифры от 1900 до {current}" in r.text
        for mode, year in [("mixed", ""), ("mixed", "1900"), (["mixed", "initial"], "1900"), ("x", "1900")]:
            assert (await client.post(create, data=dict(packing_mode=mode, service_year=year))).status_code == 200
        assert (await client.post(create + "?service_year=2", data={"service_year": "1900"})).status_code == 200
        assert await pg_session.scalar(text("SELECT count(*) FROM boxes")) == 2
        assert (await client.post(create, data={"packing_mode": "mixed"})).status_code == 303
        assert await pg_session.scalar(text("SELECT count(*) FROM boxes WHERE service_year IS NULL")) == 1
        assert (await client.post(change, data=dict(base, command_id=str(uuid4()), service_year=str(current)))).status_code == 303
        for path, fields in [("/packing/scan-card", dict(qr_payload=qr())),
                             ("/packing/manual-card", dict(card_number="Q15", full_name="Test", birth_date="1980-01-01"))]:
            assert (await client.post(path, data=dict(base, **fields, service_year="2"))).status_code == 200
        assert not await pg_session.scalar(text("SELECT count(*) FROM cards"))
        assert (await client.post("/packing/scan-card", data=dict(base, qr_payload=qr()))).status_code == 303
        data = dict(base, reason="Q15 reason", command_id=str(uuid4()), service_year=str(current + 1))
        failure = await client.post(change, data=data)
        assert failure.status_code == 200 and 'value="Q15 reason"' in failure.text and "<details open>" in failure.text
        assert await pg_session.scalar(text("SELECT service_year FROM cards")) == current
        for _ in range(2):
            assert (await client.post(change, data=dict(data, service_year="1900"))).status_code == 303
        assert await pg_session.scalar(text("SELECT service_year FROM boxes WHERE id=:bid"), {"bid": UUID(bid)}) == 1900
        assert await pg_session.scalar(text("SELECT service_year FROM cards")) == 1900



@pytest.mark.asyncio
async def test_mixed_and_calendar_scope(pg_session):
    _, _, _, _, _, archive, central, _ = await seed_locations(pg_session)
    app = create_app(Config(database_url=os.environ["MEDARCHIVE_DATABASE_URL"], postgres_enabled=True,
                            auth_backend="postgresql", secret_key="synthetic-q15-integration-secret"))

    async def override():
        async with AsyncSession(bind=await pg_session.connection(), expire_on_commit=False,
                                join_transaction_mode="create_savepoint") as session:
            await session.execute(text("SET LOCAL ROLE medarchive_runtime"))
            yield session

    app.dependency_overrides[get_pg_session] = override
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for actor, path in [(archive, "/placement/new-internal-box"), (central, "/central/packing/new-box")]:
            client.cookies.set("session", get_auth().create_session_token(actor))
            assert (await client.get("/packing", headers={"X-Packing-Calendar": "1"})).status_code == 403
            assert (await client.post("/packing/new-box", data={"service_year": "1900"})).status_code == 403
            response = await client.post(path, data={"service_year": "1900"})
            assert response.status_code == 200 and "год не передаются" in response.text
        assert not await pg_session.scalar(text("SELECT count(*) FROM boxes"))
