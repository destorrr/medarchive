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
    if await db.fetchval("SELECT version_num FROM public.alembic_version") == "0077_manifest_checks":
        await verify_manifests(db)


async def verify_manifests(db):
    require(not await db.fetchval("SELECT EXISTS(SELECT FROM public.manifest_pending)"),
            "committed manifest work")
    require(not await db.fetchval("""SELECT has_table_privilege('medarchive_runtime',
        'public.manifest_pending','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"""),
        "runtime manifest work privileges")
    actual = await db.fetch("""
        SELECT c.relname, t.tgtype, t.tgargs FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE t.tgfoid='public.medarchive_mark_manifest()'::regprocedure
          AND c.relnamespace='public'::regnamespace AND t.tgname='trg_00_mark_manifest'
          AND t.tgenabled='O' AND t.tgqual IS NULL AND t.tgattr=''::int2vector
          AND t.tgconstraint=0 AND NOT t.tgdeferrable
    """)
    require({r[0]: (r[1], r[2]) for r in actual} == {
        "cards": (17, b"trg_cards_rehearsal_manifest\0"),
        "shipment_cards": (29, b"trg_shipment_cards_rehearsal_manifest\0trg_p09_manifest_consistency\0"),
        "archive_request_items": (21, b"trg_p09_manifest_consistency\0trg_rehearsal_parent_fulfillment\0"
                                      b"trg_target_request_consistency\0"),
    }, "wrong manifest sources or constraints")
    for row in actual:
        for name in row[2].decode().rstrip("\0").split("\0"):
            require(await db.fetchval("""SELECT tgenabled='O' AND tgconstraint<>0
                AND tgdeferrable AND tginitdeferred AND tgtype=$3 AND tgqual IS NULL
                AND tgattr=''::int2vector FROM pg_trigger WHERE tgrelid=to_regclass($1)
                AND tgname=$2""", "public."+row[0], name, row[1]), "wrong deferred constraint "+name)
    routines = await db.fetch("""SELECT proname, encode(sha256(convert_to(pg_get_functiondef(oid),'UTF8')),'hex')
        FROM pg_proc WHERE pronamespace='public'::regnamespace AND proowner='medarchive_owner'::regrole
        AND proname=ANY($1) AND prosecdef AND NOT EXISTS (
            SELECT FROM aclexplode(coalesce(proacl,acldefault('f',proowner))) WHERE grantee<>proowner)
    """, list(MANIFEST_HASHES))
    require(dict(routines) == MANIFEST_HASHES, "wrong manifest definitions or privileges")


MANIFEST_HASHES = {
    "medarchive_check_p09_manifest_deferred": "fb062f24c8d1d77894787696ed830075fd7336d8b110b7d53dee894e02808330",
    "medarchive_check_target_request_deferred": "07b187ba8e449b475648c2b29868eff2173702fffc42b081e8ef3fc8c06b45dc",
    "medarchive_mark_manifest": "a644eef1710a5ebe6b7da22ee06152eae7bee8d577dc1590c9e696c30006ea40",
    "medarchive_rehearsal_parent_fulfillment": "0153eabba7f3b18f09e2e6f296f033e2d8ca8a09585ca75703abbcac53b5bc65",
    "medarchive_rehearsal_validate_ordinary": "857bc4b6517e7d8eecacb60f9bed8c71ec5f3f86cd83dcb8616afb61444f15d9",
    "medarchive_validate_cargo": "35c568d7ae4a2b723960202b80f19418c211f85352a3b560786981d548301116",
}
