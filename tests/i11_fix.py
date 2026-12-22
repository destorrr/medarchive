"""I11-E03B-FIX-01. Real PG waits, actual ASGI handlers, no injected exceptions."""
import asyncio
import json
import secrets
from uuid import UUID, uuid4

import asyncpg
import httpx
from sqlalchemy import event, text

from medarchive.adapters.postgresql.database import Database
from medarchive.config import Config
from medarchive.dependencies import get_pg_database
from medarchive.main import create_app
from tests.i11_lab import empty_cluster, provision_reference, run
from tests.i11_load import directory, dsn
from tests.migrations.check_i11_concurrency import race_snapshot
from tests.migrations.check_q15 import create
from tests.migrations.p00_catalog import require


async def isolation(urls, actor, location):
    defaults = {}
    for role in ("postgres", "migrator", "runtime", "backup"):
        conn = await asyncpg.connect(dsn(urls[role]))
        try:
            defaults[role] = await conn.fetchval("SHOW default_transaction_isolation")
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                require(await conn.fetchval("SHOW transaction_isolation") == "repeatable read"
                        and await conn.fetchval("SHOW transaction_read_only") == "on", "snapshot")
            if role == "runtime":
                try:
                    async with conn.transaction():
                        await create(conn, actor, location, 2025, uuid4())
                except asyncpg.FeatureNotSupportedError as exc:
                    require(exc.sqlstate == "0A000", "wrong isolation rejection")
                else:
                    raise AssertionError("incompatible writer committed")
        finally:
            await conn.close()
    require(list(defaults.values()) == ["repeatable read", "repeatable read", "serializable",
                                        "repeatable read"], "unexpected defaults")
    db = Database(urls["runtime"], pool_size=1, max_overflow=0)
    try:
        pids = set()
        for _ in range(2):
            async with db.transaction() as session:
                pids.add(await session.scalar(text("SELECT pg_backend_pid()")))
                require(await session.scalar(text("SHOW transaction_isolation")) == "read committed",
                        "writer isolation")
        require(len(pids) == 1, "pool reuse")
    finally:
        await db.close()
    print(json.dumps(dict(defaults=defaults, pooled="read committed", rejected="0A000",
                          snapshot="repeatable read, read only")))


async def conflict(client, blocker, observer, box, location, phase, errors, baseline):
    before = await race_snapshot(observer)
    form = dict(box_id=str(box), command_id=str(uuid4()), qr_payload=json.dumps(dict(
        version=1, card_number=str(uuid4()), full_name="Тест Синтетика", birth_date="1990-01-01")))
    path = "/packing/scan-card"
    async with asyncio.timeout(15), blocker.transaction(isolation="read_committed"):
        await blocker.execute("SET LOCAL deadlock_timeout='8s'")
        if phase.startswith("commit"):
            await blocker.execute("SELECT pg_advisory_xact_lock(7602,hashtext($1::uuid::text))", box)
        else:
            await blocker.execute("SELECT FROM locations WHERE id=$1 FOR UPDATE", location)
        accept = "application/json" if phase == "commit-json" else "text/html"
        post = asyncio.create_task(client.post(path, data=form, headers={"Accept": accept}))
        while True:
            wait = await observer.fetchrow("""
                SELECT query, wait_event FROM pg_stat_activity WHERE usename='medarchive_runtime'
                AND $1=ANY(pg_blocking_pids(pid))
            """, blocker.get_server_pid())
            if wait:
                break
            require(not post.done(), "POST completed without contention")
            await asyncio.sleep(.01)
        require(("COMMIT" if phase.startswith("commit") else "MEDARCHIVE_REGISTER_CARD_COMMAND")
                in wait["query"].upper(), "unexpected waiting statement")
        await blocker.execute("SELECT FROM boxes WHERE id=$1 FOR UPDATE", box)
        response = await post
    require(errors == ["40P01"], f"unexpected database errors {errors}")
    errors.clear()
    require(await race_snapshot(observer) == before, "partial effects")
    print(json.dumps(dict(phase=phase, wait=wait["wait_event"], sqlstate="40P01",
                          status=response.status_code, unchanged_tables=len(before))), flush=True)
    require(response.status_code == (500 if baseline else 409), "response")
    if not baseline:
        if phase == "commit-json":
            require("Повторите" in response.json()["detail"], "JSON retry hint")
        else:
            require(f'/packing?box_id={box}' in response.text, "missing return link")
        require("Повторите" in response.text and response.headers["X-Medarchive-Conflict"] == "retry"
                and "no-store" in response.headers["cache-control"]
                and all(term not in response.text.lower() for term in
                        ("40p01", "asyncpg", "deadlock", "select ", "sqlalchemy", form["command_id"])),
                "unsafe feedback")
    context = await client.get(f"/packing?box_id={box}")
    require(context.status_code == 200 and str(box) in context.text, "lost context")
    require((await client.post(path, data=form)).status_code == 303, "retry")
    after = await race_snapshot(observer)
    delta = {t: len(after[t] - before[t]) for t in after if after[t] != before[t]}
    print(json.dumps(dict(retry=delta)), flush=True)
    require(delta == dict(cards=1, box_card_memberships=1, command_ledger=1, domain_events=2),
            "unexpected retry effects")
    require((await client.post(path, data=form)).status_code == 303
            and await race_snapshot(observer) == after, "duplicate effects")
    print(json.dumps(dict(context=200, retry=303, replay=303, duplicate_effects=False)))


async def exercise(urls, baseline=False):
    password, workers, *_ = await directory(urls)
    actor, location = workers[0]
    if not baseline:
        await isolation(urls, actor, location)
    observer = await asyncpg.connect(dsn(urls["postgres"]))
    blocker = await asyncpg.connect(dsn(urls["postgres"]))
    runtime = await asyncpg.connect(dsn(urls["runtime"]))
    try:
        async with runtime.transaction(isolation="read_committed"):
            box = UUID((await create(runtime, actor, location, 2025, uuid4()))["result_payload"]["box_id"])
        app = create_app(Config(database_url=urls["runtime"], environment="production",
                                secret_key=secrets.token_hex(32), transport="https", cookie_secure=True))
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=transport, base_url="https://lab", headers={"Origin": "https://lab", "Accept": "text/html"}
        ) as client:
            errors = []
            event.listen((await get_pg_database()).engine.sync_engine, "handle_error",
                         lambda ctx: errors.append(getattr(ctx.original_exception, "sqlstate", None)))
            require((await client.post("/login", data=dict(username="lab-0", password=password))).status_code
                    == 303, "login")
            for phase in ("statement", "commit", "commit-json"):
                await conflict(client, blocker, observer, box, location, phase, errors, baseline)
    finally:
        for conn in (observer, blocker, runtime):
            await conn.close()


if __name__ == "__main__":
    with empty_cluster(serializable=True) as (root, passwords, env):
        urls = provision_reference("lab", passwords, env)
        # 0076 checks current_setting('transaction_isolation') itself during upgrade.
        run("psql", "-X", "-d", "lab", "-v", "ON_ERROR_STOP=1", "-c",
            "DO $$ BEGIN ASSERT current_setting('default_transaction_isolation')='serializable';"
            "ASSERT (SELECT version_num FROM alembic_version)='0076_local_consistency'; END $$", env=env)
        run("psql", "-X", "-d", "lab", "-v", "ON_ERROR_STOP=1", "-c",
            "ALTER DATABASE lab SET default_transaction_isolation='repeatable read';"
            "ALTER ROLE medarchive_runtime SET default_transaction_isolation='serializable'", env=env)
        asyncio.run(exercise(urls))
