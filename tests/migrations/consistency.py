"""Verify installed 0076 trigger bodies, event coverage and the entire restored dataset."""
from pathlib import Path

from tests.migrations.p00_catalog import require

SQL = Path(__file__).resolve().parents[2] / "migrations/sql"
VIOLATIONS = (SQL / "0076_box_card_violations.sql").read_text().strip()


async def verify_consistency(db):
    template = (SQL / "0076_consistency.sql").read_text().split("$$")[1]
    source = await db.fetchval("""
        SELECT prosrc FROM pg_proc
        WHERE oid='public.medarchive_assert_box_card_consistency()'::regprocedure
          AND proowner='medarchive_owner'::regrole AND NOT prosecdef AND provolatile='v'
          AND proconfig=ARRAY['search_path=pg_catalog, pg_temp']
    """)
    require(source == template.replace("/* violations */", VIOLATIONS), "wrong 0076 consistency function")
    tables = await db.fetch("""
        SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE t.tgfoid='public.medarchive_assert_box_card_consistency()'::regprocedure
          AND c.relnamespace='public'::regnamespace
          AND t.tgname='trg_' || c.relname || '_box_card_consistency'
          AND t.tgtype=29 AND t.tgenabled='O' AND t.tgqual IS NULL AND t.tgattr=''::int2vector
          AND t.tgconstraint<>0 AND t.tgdeferrable AND t.tginitdeferred
        ORDER BY c.relname
    """)
    require([r[0] for r in tables] == ["box_card_memberships", "box_cycles", "boxes", "cards"],
            "incomplete 0076 trigger coverage")
    require(not await db.fetchval("SELECT EXISTS (" + VIOLATIONS + ")"), "inconsistent active memberships")
