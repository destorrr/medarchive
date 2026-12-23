"""Opt-in PG16 laboratory. Durations include real, unmodified deferred COMMIT."""

import asyncio
import json
from pathlib import Path
from time import perf_counter
from uuid import UUID

import asyncpg

from tests.i11_bulk import counts, inventory, loose
from tests.i11_lab import empty_cluster, provision_reference
from tests.i11_load import directory, dsn
from tests.i11_manifests import draft, fixture
from tests.i11_performance import ms
from tests.migrations.check_p00 import command
from tests.migrations.consistency import verify_consistency
from tests.migrations.p00_catalog import require


def emit(**row):
    print(json.dumps(row), flush=True)


async def measure(db, sessions, name, size, ops):
    peak = {}
    finished = asyncio.Event()
    ready = asyncio.Barrier(len(ops))
    rows = [{} for _ in ops]

    # All worker PIDs are children of our disposable local PG16 server.
    memory = [Path(f"/proc/{c.get_server_pid()}/smaps_rollup") for c in sessions]

    async def monitor():
        while not finished.is_set():
            for k, v in (await inventory(db)).items():
                peak[k] = max(v, peak.get(k, 0))
            if all(path.exists() for path in memory):
                pss = sum(
                    int(line.split()[1])
                    for path in memory
                    for line in path.read_text().splitlines()
                    if line.startswith("Pss:")
                )
                peak["worker_pss_kib"] = max(pss, peak.get("worker_pss_kib", 0))
            try:
                await asyncio.wait_for(finished.wait(), 0.02)
            except TimeoutError:
                pass

    async def run(c, op, row):
        await ready.wait()
        start = perf_counter()
        try:
            async with c.transaction():
                result = await op(c)
                row["sql_ms"] = ms(start)
                commit = perf_counter()
            row["commit_ms"] = ms(commit)
            return result
        except asyncpg.PostgresError as exc:
            row["sqlstate"] = exc.sqlstate
            raise
        finally:
            row["elapsed_ms"] = ms(start)

    before = await counts(db)
    start = perf_counter()
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(monitor())
            tasks = [group.create_task(run(sessions[i], op, rows[i])) for i, op in enumerate(ops)]
            await asyncio.gather(*tasks)
            elapsed = ms(start)
            finished.set()
    finally:
        emit(operation=name, n=size, sessions=len(ops), rows=rows, peak=peak)
    after = await counts(db)
    require(after["ledger"] - before["ledger"] == len(ops) * (2 if name == "draft" else 1), name)
    require(not await db.fetchval("SELECT EXISTS(SELECT FROM manifest_pending)"), "pending after commit")
    require((await inventory(db))["advisory"] == 0, "leaked locks")
    emit(wall_ms=elapsed, delta={k: after[k] - v for k, v in before.items()})
    return [t.result() for t in tasks]


async def single_series(db, sessions, workers, archive, courier, receiver, n, timed):
    actor, loc = workers[0]
    info = await fixture(db, sessions[0], workers[0], courier, archive, n)
    await db.execute("ANALYZE")
    sid = await timed("draft", lambda c: draft(c, info))
    await timed(
        "cancel",
        lambda c: command(c, "shipment_draft", actor, "cancel", sid, None, None, None, []),
    )
    require(
        await db.fetchval("SELECT status FROM shipments WHERE id=$1", sid) == "cancelled",
        "cancel",
    )
    sid = await timed("draft", lambda c: draft(c, info))
    await timed("handover", lambda c: command(c, "shipment_transport", actor, "handover", sid, None))
    for box in info[-1]:
        result = await timed(
            "receive_box",
            lambda c, box=box: command(c, "receive_box", receiver, sid, box, n // 2, False),
            n // 2,
        )
        require(result["accepted"], "receipt")
    cards = await loose(db, loc, n, destination=archive)
    await db.execute("ANALYZE")
    r = await timed("request", lambda c: command(c, "grouped_draft", actor, "create", None, cards))
    rid = UUID(r["request_id"])
    await timed("submit", lambda c: command(c, "grouped_draft", actor, "submit", rid, []))
    await timed("start", lambda c: command(c, "grouped_process", receiver, "start", rid, None, None, ""))
    items = await db.fetchval("SELECT array_agg(id) FROM archive_request_items WHERE request_id=$1", rid)
    await timed("found", lambda c: command(c, "grouped_found", receiver, rid, items))
    r = await timed(
        "issue_draft",
        lambda c: command(c, "grouped_fulfill", receiver, "create", rid, None, courier),
    )
    issue = UUID(r["shipment_id"])
    await timed("issue", lambda c: command(c, "grouped_fulfill", receiver, "handover", None, issue, None))
    await timed("issue_receipt", lambda c: command(c, "issue_receipt", actor, issue, n, False, None, None))
    ids = [sid, issue]
    require(
        await db.fetchval("SELECT count(*) FROM shipments WHERE id=ANY($1) AND status='received'", ids) == 2,
        "completed",
    )


async def series(urls, parallel, smoke=False):
    _, workers, courier, archive, receiver = await directory(urls)
    db = await asyncpg.connect(dsn(urls["postgres"]))
    sessions = [await asyncpg.connect(dsn(urls["runtime"])) for _ in range(5 if parallel else 1)]
    try:
        emit(
            settings=dict(
                await db.fetch("""SELECT name, setting FROM pg_settings WHERE name IN
            ('server_version','max_locks_per_transaction','max_connections','max_prepared_transactions',
             'shared_memory_size','shared_buffers','jit','default_transaction_isolation','statement_timeout')""")
            )
        )
        for n in (100,) if smoke else (100, 1000, 5000, 10000):

            async def timed(label, call, size=n):
                return (await measure(db, sessions, label, size, [call]))[0]

            if parallel:

                async def prepare(i, size=n):
                    info = await fixture(db, sessions[i], workers[i], courier, archive, size)
                    sid = await draft(sessions[i], info)
                    return sid, lambda c: command(c, "shipment_transport", info[0], "handover", sid, None)

                jobs = [await prepare(i) for i in range(5)]
                await db.execute("ANALYZE")
                await measure(db, sessions, "five_handover", n, [job for _, job in jobs])
                ids = [sid for sid, _ in jobs]
                require(
                    await db.fetchval("SELECT count(*) FROM cards WHERE current_shipment_id=ANY($1)", ids)
                    == 5 * n,
                    "transit",
                )
            else:
                await single_series(db, sessions, workers, archive, courier, receiver, n, timed)
            await verify_consistency(db)
            await db.execute("SELECT medarchive_validate_target_manifest(id) FROM shipments")
            emit(verified=n, counts=await counts(db))
    finally:
        for c in [db, *sessions]:
            await c.close()


if __name__ == "__main__":
    import sys

    with empty_cluster(locks=1024) as (_, passwords, env):
        urls = provision_reference("lab", passwords, env)
        asyncio.run(series(urls, "--five" in sys.argv, "--smoke" in sys.argv))
