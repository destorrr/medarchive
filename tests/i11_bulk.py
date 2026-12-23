"""I11-E03B-FIX-01. Isolated synthetic PG16 capacity rehearsal."""
import argparse
import asyncio
import json
import re
from time import perf_counter
from uuid import UUID, uuid4

import asyncpg
from sqlalchemy import text

from medarchive.adapters.postgresql.database import Database
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from tests.i11_lab import empty_cluster, provision_reference
from tests.i11_load import directory, dsn
from tests.i11_performance import ms
from tests.migrations.check_p00 import command
from tests.migrations.consistency import verify_consistency
from tests.migrations.p00_catalog import require

LOCAL_CHECK = """SET CONSTRAINTS trg_cards_box_card_consistency,
    trg_boxes_box_card_consistency, trg_box_card_memberships_box_card_consistency IMMEDIATE"""


def emit(**data):
    print(json.dumps(data), flush=True)


async def inventory(db):
    return dict(await db.fetchrow("""
        SELECT count(*) AS total, count(*) FILTER (WHERE NOT fastpath) AS slow,
               count(*) FILTER (WHERE locktype='advisory') AS advisory,
               count(*) FILTER (WHERE locktype='advisory' AND classid=7601 AND objsubid=2) AS cards,
               count(*) FILTER (WHERE locktype='advisory' AND classid=7602 AND objsubid=2) AS boxes,
               count(*) FILTER (WHERE NOT granted) AS waiting
        FROM pg_locks
    """))


async def measured(db, name, size, sessions, operations, *, hold=False):
    """Align independent writers before checking and hold successes for a peak sample."""
    peak = {}
    samples = 0

    async def sample():
        nonlocal samples
        for key, value in (await inventory(db)).items():
            peak[key] = max(peak.get(key, 0), value)
        samples += 1

    finished = asyncio.Event()

    async def observe():
        while not finished.is_set():
            await sample()
            try:
                await asyncio.wait_for(finished.wait(), .025)
            except TimeoutError:
                pass

    barrier = asyncio.Barrier(len(operations))
    release = asyncio.Event()
    ready = [asyncio.Event() for _ in operations]
    rows = [{} for _ in operations]

    async def writer(i, op):
        conn = sessions[i]
        row = rows[i]
        result = None
        await barrier.wait()
        start = perf_counter()
        try:
            async with conn.transaction(isolation="read_committed"):
                timeout = 30 if name.startswith("handover") and size > 1000 else 90
                if name == "repack":
                    timeout = 180
                await conn.execute(f"SET LOCAL statement_timeout='{timeout}s'")
                row["stage"] = "command"
                result = await op(conn)
                row["command_ms"] = ms(start)
                if hold:
                    await barrier.wait()
                row["stage"] = "0076"
                await conn.execute(LOCAL_CHECK)
                row["local_ms"] = ms(start)
                row["stage"] = "remaining"
                await conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
                row["checked_ms"] = ms(start)
                if hold:
                    ready[i].set()
                    await release.wait()
                row["stage"] = "commit"
            row["stage"] = "committed"
            return result
        except asyncpg.PostgresError as exc:
            row["sqlstate"] = exc.sqlstate
            barrier_pending = hold and len(operations) > 1 and "command_ms" not in row
            if exc.sqlstate not in ("53200", "57014") or size <= 100 or barrier_pending:
                raise
            if exc.sqlstate == "53200":
                require("shared memory" in exc.message, "unexpected memory failure")
                row["error"] = exc.message
            if exc.context:
                row["functions"] = sorted(set(re.findall(r"function (?:public\.)?(medarchive_\w+)", exc.context)))
        finally:
            row["elapsed_ms"] = ms(start)
            ready[i].set()

    before = await counts(db)
    async with asyncio.timeout(240), asyncio.TaskGroup() as group:
        monitor = group.create_task(observe())
        tasks = [group.create_task(writer(i, op)) for i, op in enumerate(operations)]
        await asyncio.gather(*(r.wait() for r in ready))
        finished.set()
        await monitor
        await sample()
        release.set()
        await asyncio.gather(*tasks)
    after = await counts(db)
    delta = {k: after[k] - v for k, v in before.items()}
    emit(operation=name, n=size, sessions=len(tasks), samples=samples, peak=peak, rows=rows, delta=delta)
    committed = sum(r["stage"] == "committed" for r in rows)
    require(delta["ledger"] == committed * (3 if name == "handover_both_receipts" else 1), "ledger mismatch")
    if not committed:
        require(not any(delta.values()), "partial transaction")
    if name in ("independent", "solo", "pack_half", "archive_pack", "hot"):
        require(delta["events"] == committed * (size + 1), "event mismatch")
        require(delta["members"] == (0 if name == "hot" else committed * size), "membership mismatch")
    if name == "repack":
        require(delta["events"] == committed * (2 * size + 1) and not delta["members"], "regroup events")
    if name == "independent" and committed == len(rows):
        require(peak["advisory"] >= size * len(rows), "missing simultaneous lock sample")
    if name in ("handover", "receive"):
        require(delta["transit"] == committed * size * (1 if name == "handover" else -1), "transit")
    await verify_consistency(db)
    require((await inventory(db))["advisory"] == 0, "leaked locks")
    return [task.result() for task in tasks]


async def counts(db):
    return dict(await db.fetchrow("""
        SELECT (SELECT count(*) FROM domain_events) AS events,
            (SELECT count(*) FROM command_ledger) AS ledger,
            (SELECT count(*) FROM box_card_memberships WHERE removed_at IS NULL) AS members,
            (SELECT count(*) FROM cards WHERE current_shipment_id IS NOT NULL) AS transit
    """))


async def loose(db, location, size, *, destination=None):
    # Test fixture only. Triggers remain enabled, including at the fixture commits.
    ids = []
    for offset in range(0, size, 500):
        rows = await db.fetch("""
            INSERT INTO cards(card_number,full_name,date_of_birth,origin_branch_id,current_location_id,service_year)
            SELECT gen_random_uuid()::text,'Тест Синтетика','1990-01-01',l.branch_id,coalesce($3,l.id),2025
            FROM locations l CROSS JOIN generate_series(1,$2::integer) WHERE l.id=$1 RETURNING id
        """, location, min(500, size - offset), destination)
        ids.extend(r["id"] for r in rows)
    require(len(ids) == size, "fixture")
    return ids


def pack(worker, ids, year=2025):
    async def execute(conn):
        result = json.loads(await conn.fetchval("""
            SELECT medarchive_pack_command($1,$2,NULL,$3::uuid[],'create',false,$4,$4,$5)
        """, *worker, ids, uuid4(), year))
        require(result["result_code"] == "success", result["result_code"])
        return UUID(result["result_payload"]["box_id"])
    return execute


async def colleagues(url, actor):
    db = Database(url)
    try:
        async with db.transaction() as s:
            service = PostgreSQLAdminService(s)
            admin = await s.scalar(text("SELECT id FROM users WHERE username='lab-admin'"))
            branch, hashed = (await s.execute(text(
                "SELECT branch_id,password_hash FROM users WHERE id=:id"), {"id": actor})).one()
            actors = [actor]
            for i in range(4):
                user = await service.create_user(username=f"bulk-{i}", full_name=f"Тест Оператор {i}",
                    role="branch", branch_id=branch, password_hash=hashed, actor_id=admin)
                actors.append(user.id)
            for user in actors:
                await service.set_permission(user, code="card_correct", enabled=True, actor_id=admin)
            return actors
    finally:
        await db.close()


async def series(urls, sizes, mode):
    _, workers, courier, archive, receiver = await directory(urls)
    actor, location = workers[0]
    actors = await colleagues(urls["runtime"], actor)
    db = await asyncpg.connect(dsn(urls["postgres"]))
    sessions = [await asyncpg.connect(dsn(urls["runtime"])) for _ in range(5)]
    try:
        settings = {r["name"]: r["setting"] for r in await db.fetch("""
            SELECT name,setting FROM pg_settings WHERE name IN ('server_version','max_locks_per_transaction',
              'max_connections','max_prepared_transactions','max_worker_processes','max_wal_senders',
              'autovacuum_max_workers','shared_buffers','jit')
        """)}
        allocation = dict(await db.fetch("""
            SELECT name, allocated_size FROM pg_shmem_allocations WHERE name IN ('LOCK hash','PROCLOCK hash')
        """))
        emit(settings=settings, mode=mode, start=await inventory(db), allocated_bytes=allocation)
        for n in sizes:
            async def single(label, op, size=n):
                return (await measured(db, label, size, sessions, [op], hold=True))[0]

            if mode in ("repack", "all"):
                ids = await loose(db, location, n, destination=archive)
                await db.execute("ANALYZE cards")
                source = await single("archive_pack", pack((receiver, archive), ids, None))
                if source:
                    await db.execute("ANALYZE box_card_memberships")
                    moved = await single("repack", lambda c: command(c, "repack", receiver, source, None, ids))
                    target = UUID(moved["target_box_id"]) if moved else source
                    require(await db.fetchval("""SELECT count(*) FROM box_card_memberships
                        WHERE box_id=$1 AND card_id=ANY($2) AND removed_at IS NULL""", target, ids) == n,
                        "partial regroup")

            if mode in ("packing", "all"):
                batches = [await loose(db, loc, n) for _, loc in workers[:5]]
                await db.execute("ANALYZE cards, box_card_memberships, boxes")
                boxes = await measured(db, "independent", n, sessions,
                    [pack(w, ids) for w, ids in zip(workers, batches)], hold=True)
                for ids, box in zip(batches, boxes):
                    linked = await db.fetchval("""SELECT count(*) FROM box_card_memberships
                        WHERE card_id=ANY($1) AND removed_at IS NULL""", ids)
                    require(linked == (n if box else 0), "partial pack")
                hot = await single("solo", pack(workers[0], await loose(db, location, n)))
                if hot:
                    await db.execute("ANALYZE cards, box_card_memberships, boxes")

                    def change(i):
                        return lambda c: command(c, "box_year", actors[i], hot, 2010+i, "Тест")
                    results = await measured(db, "hot", n, sessions, [change(i) for i in range(5)])
                    require(all(r is None or r["cards"] == n for r in results), "hot year")
            if mode in ("shipping", "all"):
                halves = [await loose(db, location, n // 2) for _ in range(2)]
                await db.execute("ANALYZE cards, box_card_memberships, boxes")
                boxes = [await single("pack_half", pack(workers[0], ids), n // 2) for ids in halves]
                require(all(boxes), "two boxes")
                await db.execute("ANALYZE cards, box_card_memberships, boxes, domain_events")

                async def draft():
                    payload = await single("draft", lambda c: command(c, "shipment_draft", actor,
                                           "create", None, location, archive, courier, []))
                    sid = UUID(payload["shipment_id"])
                    await single("fill", lambda c: command(c, "shipment_draft", actor,
                                 "edit", sid, location, archive, courier, boxes))
                    return sid

                sid = await draft()
                await single("cancel", lambda c: command(c, "shipment_draft", actor, "cancel",
                             sid, None, None, None, []))
                require(await db.fetchval("SELECT status FROM shipments WHERE id=$1", sid) == "cancelled",
                        "cancel")
                sid = await draft()
                await single("handover", lambda c: command(c, "shipment_transport", actor, "handover", sid, None))
                if await db.fetchval("SELECT status FROM shipments WHERE id=$1", sid) == "in_transit":
                    for box in boxes:
                        await single("receive", lambda c: command(c, "receive_box", receiver,
                                     sid, box, n // 2, False), n // 2)
                else:
                    # A timed-out standalone handover cannot be received by another session.
                    # Probe the same protected calls atomically with all checks still enabled.
                    async def combined(conn):
                        await command(conn, "shipment_transport", actor, "handover", sid, None)
                        for box in boxes:
                            result = await command(conn, "receive_box", receiver, sid, box, n // 2, False)
                            require(result["accepted"], "receipt")
                        return True

                    await single("handover_both_receipts", combined)
                await db.execute("SELECT medarchive_validate_target_manifest($1)", sid)
                status = await db.fetchval("SELECT status FROM shipments WHERE id=$1", sid)
                if n == 100:
                    require(status == "received", "two receipts")
                if status == "received":
                    require(await db.fetchval("""SELECT count(*) FROM shipment_cards sc JOIN cards c
                        ON c.id=sc.card_id WHERE sc.shipment_id=$1 AND c.current_location_id=$2
                        AND sc.received_at IS NOT NULL""", sid, archive) == n, "receipt location")
                emit(n=n, shipment=status)
            await verify_consistency(db)
            emit(n=n, consistent=True, counts=await counts(db))
    finally:
        for conn in [db, *sessions]:
            await conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    series_size = parser.add_mutually_exclusive_group()
    series_size.add_argument("--full", action="store_true")
    series_size.add_argument("--size", type=int, choices=[100, 1000, 5000, 10000], default=100)
    parser.add_argument("--locks", type=int, choices=[64, 1024], default=64)
    parser.add_argument("--mode", choices=["packing", "shipping", "repack", "all"], default="all")
    args = parser.parse_args()
    with empty_cluster(locks=args.locks) as (_, passwords, env):
        urls = provision_reference("lab", passwords, env)
        asyncio.run(series(urls, [100, 1000, 5000, 10000] if args.full else [args.size], args.mode))
