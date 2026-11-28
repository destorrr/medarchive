"""Receipt invalidation storage and privilege boundary."""
import pytest
from sqlalchemy import text
from tests.adapters.test_postgresql_shipment_workflow import pg_session


@pytest.mark.asyncio
async def test_receipt_invalidation_schema(pg_session):
    c = await pg_session.connection()
    assert await c.scalar(text("""
        SELECT count(*) FROM pg_constraint
        WHERE conrelid='public.box_receipt_invalidations'::regclass AND contype='f'
    """)) == 4
    assert await c.scalar(text("""
        SELECT count(*) FROM pg_trigger
        WHERE tgrelid='public.box_receipt_invalidations'::regclass
          AND tgname='trg_receipt_invalidation_history' AND tgenabled='O'
    """)) == 1
    assert await c.scalar(text("""
        SELECT prosecdef AND 'search_path=pg_catalog, pg_temp'=ANY(proconfig)
        FROM pg_proc WHERE oid='public.medarchive_guard_receipt_invalidation()'::regprocedure
    """))
