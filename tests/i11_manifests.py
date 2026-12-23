"""I11-E03B-FIX-02. Only synthetic PG16 databases created by this module."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from time import perf_counter
from uuid import UUID

import asyncpg

from tests.i11_bulk import loose, pack
from tests.i11_lab import empty_cluster, provision_reference, run
from tests.i11_load import directory, dsn, exercise, seed
from tests.i11_performance import ms
from tests.migrations.check_p00 import command
from tests.migrations.check_q15 import COMMANDS, MARKERS
from tests.migrations.p00_catalog import catalog, require

BASE = "0076_local_consistency"
SQL = Path("migrations/sql")


async def fixture(db, c, worker, courier, archive, n):
    actor, loc = worker
    cards = await loose(db, loc, n)
    await db.execute("ANALYZE cards")
    boxes = [await pack(worker, part)(c) for part in (cards[: n // 2], cards[n // 2 :])]
    await db.execute("ANALYZE box_card_memberships, boxes, domain_events")
    return actor, loc, archive, courier, boxes


async def draft(c, info):
    actor, loc, archive, courier, boxes = info
    result = await command(c, "shipment_draft", actor, "create", None, loc, archive, courier, [])
    sid = UUID(result["shipment_id"])
    await command(c, "shipment_draft", actor, "edit", sid, loc, archive, courier, boxes)
    return sid


async def linked_profile(db, c, worker, archive, courier, receiver, stage):
    actor, loc = worker
    cards = await loose(db, loc, 4, destination=archive)
    result = await command(c, "grouped_draft", actor, "create", None, cards)
    rid = UUID(result["request_id"])
    await command(c, "grouped_draft", actor, "submit", rid, [])
    await command(c, "grouped_process", receiver, "start", rid, None, None, "")
    items = await db.fetchval("SELECT array_agg(id) FROM archive_request_items WHERE request_id=$1", rid)
    await command(c, "grouped_found", receiver, rid, items)
    await c.execute("SELECT pg_stat_force_next_flush()")
    await db.execute("SELECT pg_stat_reset()")
    await command(c, "grouped_fulfill", receiver, "create", rid, None, courier)
    await c.execute("SELECT pg_stat_force_next_flush()")
    calls = dict(
        await db.fetch("SELECT funcname,calls FROM pg_stat_user_functions WHERE calls>0 ORDER BY funcname")
    )
    require(calls.get("medarchive_check_p09_manifest_deferred", 0) > 0, "inactive P09")
    print(json.dumps({"stage": stage, "issue_draft": 4, "calls": calls}))


async def profile(urls, out, stage, linked=False):
    _, workers, courier, archive, receiver = await directory(urls)
    db = await asyncpg.connect(dsn(urls["postgres"]))
    if stage != "local" and not linked:
        cat = await catalog(db, commands=COMMANDS, patches=MARKERS)
        (out / f"{stage}-catalog.json").write_text(json.dumps(cat, indent=1, default=str) + "\n")
    await db.execute("ALTER DATABASE lab SET track_functions='pl'")
    c = await asyncpg.connect(dsn(urls["runtime"]))
    try:
        if stage == "local":
            await db.execute("SET ROLE medarchive_owner")
            await db.execute((SQL / "0077_cargo.sql").read_text())
            body = await db.fetchval("""SELECT pg_get_functiondef(
                'medarchive_check_p09_manifest_deferred()'::regprocedure)""")
            await db.execute(
                body.replace("PERFORM public.medarchive_validate_target_manifest(shipment_key);", "")
            )
            await db.execute("RESET ROLE")
        if linked:
            return await linked_profile(db, c, workers[0], archive, courier, receiver, stage)
        for size in (100, 400):
            info = await fixture(db, c, workers[0], courier, archive, size)
            sid = await draft(c, info)
            await c.execute("SELECT pg_stat_force_next_flush()")
            await db.execute("SELECT pg_stat_reset()")
            start = perf_counter()
            async with c.transaction():
                await command(c, "shipment_transport", info[0], "handover", sid, None)
                sql = ms(start)
                commit = perf_counter()
            elapsed = ms(commit)
            await c.execute("SELECT pg_stat_force_next_flush()")
            stats = await db.fetch("""SELECT funcname,calls,round(total_time::numeric,3)::float8 AS ms
                FROM pg_stat_user_functions WHERE calls>0 ORDER BY funcname""")
            print(
                json.dumps(
                    {
                        "stage": stage,
                        "n": size,
                        "sql_ms": sql,
                        "commit_ms": elapsed,
                        "functions": [dict(r) for r in stats],
                    }
                ),
                flush=True,
            )
        await db.execute("LOAD 'auto_explain'")
        plans = []

        def capture(_, message):
            if "Query Text:" in message.message and any(
                s in message.message
                for s in (
                    "FROM public.shipment_cards sc JOIN public.cards",
                    "INTO total",
                    "jsonb_object_agg",
                    "count(*) FILTER (WHERE public.medarchive_rehearsal_effective_box_receipt",
                )
            ):
                plans.append(message.message)

        db.add_log_listener(capture)
        await db.execute("""SET auto_explain.log_nested_statements=on;
            SET auto_explain.log_level=notice; SET auto_explain.log_analyze=on;
            SET auto_explain.log_buffers=on; SET auto_explain.log_min_duration=0""")
        await db.execute("SELECT medarchive_validate_cargo($1)", sid)
        await asyncio.sleep(0.05)
        require(len(plans) >= 2, "nested plans")
        (out / f"{stage}-plans.txt").write_text(
            "\n".join(x.rstrip() for plan in plans for x in plan.splitlines()) + "\n"
        )
    finally:
        await c.close()
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["before", "local", "after", "http"])
    parser.add_argument("out", type=Path)
    parser.add_argument("--linked", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.stage == "http":
        with empty_cluster() as (root, passwords, env):
            urls = provision_reference("lab", passwords, env, revision=BASE)
            password = asyncio.run(seed(urls, 200000, root, dict(env, PGDATABASE="lab")))
            run(
                sys.executable,
                "-m",
                "alembic",
                "upgrade",
                "head",
                env=dict(env, MEDARCHIVE_MIGRATION_DATABASE_URL=urls["migrator"]),
            )
            result = asyncio.run(exercise(urls, password, 200000, 5, raw=True))
            (args.out / "http.json").write_text(json.dumps(result, indent=2) + "\n")
    else:
        with empty_cluster(locks=1024) as (_, passwords, env):
            urls = provision_reference(
                "lab", passwords, env, revision=BASE if args.stage in ("before", "local") else "head"
            )
            asyncio.run(profile(urls, args.out, args.stage, args.linked))
