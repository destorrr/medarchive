"""Offline PG16 verification. Use an idle reference DB on the isolated cluster."""
import argparse
import asyncio

import asyncpg

from scripts.q15_preflight import report
from tests.migrations.check_p00 import runtime_boundary
from tests.migrations.check_q15 import COMMANDS, HEAD, MARKERS
from tests.migrations.consistency import verify_consistency
from tests.migrations.p00_catalog import catalog, fingerprints, require


async def snapshot(database, compare_data):
    conn = await asyncpg.connect(database=database, server_settings={"timezone": "UTC"})
    try:
        require(conn.get_server_version().major == 16, "expected PG16")
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            require(await conn.fetchval("SELECT array_agg(version_num) FROM public.alembic_version") == [HEAD],
                    "unexpected Alembic revision")
            await verify_consistency(conn)
            cat = await catalog(conn, commands=COMMANDS, patches=MARKERS)
            require(not (await report(conn))["blockers"], "Q15 consistency")
            require(not await conn.fetchval("""
                SELECT EXISTS (SELECT FROM pg_class c WHERE relnamespace='public'::regnamespace
                  AND relkind IN ('r','p','v','m','S') AND
                  CASE WHEN relkind='S' THEN
                    NOT has_sequence_privilege('medarchive_backup',oid,'SELECT')
                    OR has_sequence_privilege('medarchive_backup',oid,'UPDATE,USAGE')
                  ELSE NOT has_table_privilege('medarchive_backup',oid,'SELECT')
                    OR has_table_privilege('medarchive_backup',oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')
                    OR has_any_column_privilege('medarchive_backup',oid,'INSERT,UPDATE,REFERENCES')
                  END)
            """), "backup permissions")
            require(await conn.fetchval("""
                SELECT count(*)=2 FROM pg_default_acl d, aclexplode(defaclacl) a
                WHERE defaclrole='medarchive_owner'::regrole AND defaclnamespace='public'::regnamespace
                  AND defaclobjtype IN ('r','S') AND grantee='medarchive_backup'::regrole
                  AND privilege_type='SELECT' AND NOT is_grantable
            """), "backup default privileges")
            data = await fingerprints(conn, cat) if compare_data else {}
            return cat, data
    finally:
        await conn.close()


async def verify(reference, target, *, compare_data=True):
    require(reference != target, "separate reference required")
    source, expected = await snapshot(reference, compare_data)
    restored, actual = await snapshot(target, compare_data)
    for section in source:
        require(source[section] == restored[section], "catalog mismatch: " + section)
    require(expected == actual, "table or sequence mismatch")
    for role in ("medarchive_runtime", "medarchive_backup"):
        conn = await asyncpg.connect(database=target)
        try:
            async with conn.transaction(readonly=True):
                await conn.execute("SET LOCAL ROLE " + role)
                await conn.execute("SELECT id FROM public.cards LIMIT 1")
            # Write probes need a regular transaction to distinguish ACL from read-only mode.
            await conn.execute("SET SESSION AUTHORIZATION " + role)
            if role == "medarchive_runtime":
                await runtime_boundary(conn)
            else:
                try:
                    await conn.execute("DELETE FROM public.cards WHERE false")
                except asyncpg.InsufficientPrivilegeError:
                    pass
                else:
                    raise RuntimeError("backup write allowed")
        finally:
            await conn.close()
    print(f"{target}: PG16/{HEAD}, exact catalog, ACL and denials OK, fingerprinted={len(actual)}")
    return len(actual)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference")
    parser.add_argument("target")
    parser.add_argument("--schema-only", action="store_true", help="reference is a clean 0076 installation")
    args = parser.parse_args()
    asyncio.run(verify(args.reference, args.target, compare_data=not args.schema_only))
