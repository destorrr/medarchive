"""PostgreSQL singleton location bootstrap tests."""

import os

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.database import Database
from medarchive.adapters.postgresql.models import Location
from medarchive.services.postgresql_bootstrap import ensure_system_locations


DATABASE_URL = os.getenv("MEDARCHIVE_DATABASE_URL")


@pytest.mark.asyncio
async def test_system_locations_bootstrap_is_idempotent():
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    database = Database(DATABASE_URL)
    connection = await database.engine.connect()
    outer_transaction = await connection.begin()
    session = AsyncSession(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        async with session.begin():
            await ensure_system_locations(session)
        async with session.begin():
            await ensure_system_locations(session)

        locations = list((await session.scalars(
            select(Location).where(Location.kind.in_(("central_office", "archive")))
        )).all())
        assert {location.kind for location in locations} == {"central_office", "archive"}
        assert len(locations) == 2
        assert all(location.is_active for location in locations)
    finally:
        await session.rollback()
        await outer_transaction.rollback()
        await session.close()
        await connection.close()
        await database.close()



@pytest.mark.asyncio
async def test_protected_bootstrap_runtime_without_location_dml():
    from sqlalchemy import text
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")
    database = Database(DATABASE_URL)
    try:
        async with database.engine.connect() as conn:
            async with conn.begin():
                if not await conn.scalar(text("SELECT to_regprocedure('public.medarchive_ensure_system_locations()') IS NOT NULL")):
                    pytest.skip("Protected bootstrap runs on committed target schema")
                # CI uses an isolated owner connection and a real restricted role.
                await conn.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
                await conn.execute(text("GRANT SELECT ON public.locations TO medarchive_runtime"))
                await conn.execute(text("REVOKE INSERT, UPDATE, DELETE ON public.locations FROM medarchive_runtime"))
                public_grant = await conn.scalar(text("""
                    SELECT EXISTS (SELECT 1 FROM pg_proc p
                        CROSS JOIN LATERAL aclexplode(p.proacl) a
                        WHERE p.oid='public.medarchive_ensure_system_locations()'::regprocedure
                          AND a.grantee=0 AND a.privilege_type='EXECUTE')
                """))
                assert not public_grant
                await conn.execute(text("SET LOCAL ROLE medarchive_runtime"))
                assert not await conn.scalar(text("SELECT has_table_privilege(current_user,'public.locations','INSERT')"))
                assert await conn.scalar(text("SELECT has_function_privilege(current_user,'public.medarchive_ensure_system_locations()','EXECUTE')"))
                session = AsyncSession(bind=conn, join_transaction_mode="create_savepoint")
                try:
                    await ensure_system_locations(session)
                    await ensure_system_locations(session)
                    assert await session.scalar(text("SELECT count(*) FROM public.locations WHERE kind IN ('archive','central_office')")) == 2
                    await session.commit()
                finally:
                    await session.close()
                await conn.execute(text("RESET ROLE"))
                await conn.rollback()
    finally:
        await database.close()
