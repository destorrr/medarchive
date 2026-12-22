"""I11-E03B. Opt-in diagnostic only. No external URL, no production data."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
from contextvars import ContextVar
from datetime import date
import json
from pathlib import Path
import re
import secrets
from threading import Event
from time import perf_counter, thread_time
from unittest.mock import patch
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy import event
from sqlalchemy.engine import Engine

from medarchive.config import Config
from medarchive.main import create_app
from medarchive.services.auth_service import AuthService
from tests.i11_lab import cluster
from tests.i11_load import dsn, exercise, seed
from tests.migrations.p00_catalog import require


def ms(start):
    return round(1000 * (perf_counter() - start), 3)


async def clone(urls, name, jit):
    # Each series gets the same committed, analyzed fixture, including the ledger.
    admin = await asyncpg.connect(dsn(urls["postgres"]).removesuffix("workload") + "postgres")
    try:
        await admin.execute(f"CREATE DATABASE {name} TEMPLATE workload")
        await admin.execute(f"ALTER DATABASE {name} SET jit = {jit}")
        if name.startswith("trace"):
            await admin.execute(f"ALTER DATABASE {name} SET track_functions = 'pl'")
    finally:
        await admin.close()
    return {role: url.removesuffix("workload") + name for role, url in urls.items()}


async def monitor(url, ready, stop):
    """Sample in another thread so synchronous password checks cannot pause sampling."""
    db = await asyncpg.connect(dsn(url))
    waits, polls, gaps = {}, 0, []
    try:
        ready.set()
        previous = perf_counter()
        while not stop.is_set():
            rows = await db.fetch("""
                SELECT l.pid, l.locktype, l.waitstart,
                       extract(epoch FROM clock_timestamp()-l.waitstart)*1000 AS age
                FROM pg_locks l JOIN pg_stat_activity a USING(pid)
                WHERE NOT l.granted AND a.datname=current_database()
                  AND a.usename='medarchive_runtime'
            """)
            for row in rows:
                key = row["pid"], row["locktype"], row["waitstart"]
                waits[key] = round(float(row["age"] or 0), 2)
            polls += 1
            gaps.append(ms(previous))
            previous = perf_counter()
            await asyncio.sleep(.005)
    finally:
        await db.close()
    return dict(polls=polls, max_gap_ms=max(gaps, default=0),
                sampled_waits=[dict(type=k[1], lower_ms=v) for k, v in waits.items()])


async def observed(url, operation, *args):
    ready, stop = Event(), Event()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(asyncio.run, monitor(url, ready, stop))
        while not ready.is_set():
            if future.done():
                future.result()
            await asyncio.sleep(.005)
        try:
            result = await operation(*args)
        finally:
            stop.set()
        return dict(result=result, locks=future.result())


current = ContextVar("request_profile", default=None)


def before(conn, cursor, statement, params, context, many):
    context.i11_start = perf_counter()


def after(conn, cursor, statement, params, context, many):
    row = current.get()
    if row is not None:
        kind = ("command" if "medarchive_register_card_command" in statement else
                "advisory" if "pg_advisory_xact_lock" in statement else "other")
        row["sql"].append([kind, ms(context.i11_start)])


async def post(client, route, data):
    row = dict(sql=[], commit=0)
    token = current.set(row)
    start, cpu = perf_counter(), thread_time()
    try:
        response = await client.post(route, data=data)
        row["wall"] = ms(start)
        row["thread_cpu"] = round(1000 * (thread_time()-cpu), 3)
        require(response.status_code == 303 and "session" in client.cookies, route)
        return row
    finally:
        current.reset(token)


async def http_series(urls, password, login_controls):
    runtime = urls["runtime"]
    db = await asyncpg.connect(dsn(runtime))
    try:
        boxes = await db.fetch("""
            SELECT DISTINCT ON (u.username) u.username, b.id
            FROM users u JOIN boxes b ON b.origin_branch_id=u.branch_id
            WHERE u.username IN ('lab-0','lab-1','lab-2','lab-3','lab-4')
              AND b.service_year=2025 AND b.status='active'
            ORDER BY u.username,b.box_number
        """)
        require(len(boxes) == 5, "authorized branches")
    finally:
        await db.close()

    app = create_app(Config(database_url=runtime, environment="production",
                            secret_key=secrets.token_hex(32), transport="https", cookie_secure=True))
    commit = asyncpg.transaction.Transaction.commit
    verify = AuthService.verify_password

    async def timed_commit(tx):
        start = perf_counter()
        await commit(tx)
        if current.get() is not None:
            current.get()["commit"] += ms(start)

    def timed_verify(auth, value, hashed):
        start = perf_counter()
        result = verify(auth, value, hashed)
        current.get().update(bcrypt=ms(start), cost=int(hashed.split("$")[2]))
        return result

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(app.router.lifespan_context(app))
        stack.enter_context(patch.object(asyncpg.transaction.Transaction, "commit", timed_commit))
        stack.enter_context(patch.object(AuthService, "verify_password", timed_verify))
        for name, listener in (("before_cursor_execute", before), ("after_cursor_execute", after)):
            event.listen(Engine, name, listener)
            stack.callback(event.remove, Engine, name, listener)

        async def clients(shared):
            group = []
            for i in range(5):
                addr = ("127.0.0.1" if shared else f"127.0.0.{i+1}", 3000+i)
                group.append(await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, client=addr), base_url="https://lab",
                    headers={"Origin": "https://lab"}, trust_env=False)))
            return group

        async def login(group):
            start = perf_counter()
            gaps = []

            async def heartbeat():
                previous = start
                while True:
                    await asyncio.sleep(.005)
                    gaps.append(ms(previous))
                    previous = perf_counter()

            timer = asyncio.create_task(heartbeat())
            try:
                rows = await asyncio.gather(*(
                    post(client, "/login", dict(username=user["username"], password=password))
                    for client, user in zip(group, boxes)
                ))
                elapsed = ms(start)
            finally:
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)
            require(all(r["bcrypt"] and r["commit"] for r in rows), "login instrumentation")
            return dict(elapsed=elapsed, max_loop_gap=max(gaps, default=0), requests=rows)

        group = await clients(True)
        result = {"single_login": await login(group[:1])}

        async def scan(i=0, repeat=2):
            form = dict(command_id=str(uuid4()), box_id=str(boxes[i]["id"]), qr_payload=json.dumps(dict(
                version=1, card_number=str(uuid4()), full_name="Тест Синтетика", birth_date="1990-01-01")))
            return [await post(group[i], "/packing/scan-card", form) for _ in range(repeat)]

        await scan()  # warm up the same pool and prepared statements
        result["pairs"] = [await scan() for _ in range(5)]
        require(all(row["commit"] and sum(kind == "command" for kind, _ in row["sql"]) == 1
                    for pair in result["pairs"] for row in pair), "scan instrumentation")

        async def parallel():
            rows = await asyncio.gather(*(scan(i, 1) for i in range(5)))
            return [row[0] for row in rows]

        await login(group)
        result["parallel"] = await observed(urls["postgres"], parallel)
        if login_controls:
            for label, shared in (("same_ip", True), ("five_ips", False)):
                result[label] = [await observed(urls["postgres"], login, await clients(shared))
                                 for _ in range(3)]
        return result


COMMAND = """
    SELECT public.medarchive_register_card_command(
        $1,$2,$3,$4,$5,NULL,'medical_system_qr',false,$6,$6)
"""
CHECK = "medarchive_assert_box_card_consistency"


async def functions(db):
    return {r["funcname"]: [r["calls"], round(r["total_time"], 3), round(r["self_time"], 3)]
            for r in await db.fetch("""
                SELECT funcname,calls,total_time,self_time FROM pg_stat_xact_user_functions
                WHERE schemaname='public' AND calls>0 ORDER BY funcname
            """)}


def delta(before, after):
    return {name: [round(a-b, 3) for a, b in zip(values, before.get(name, (0, 0, 0)))]
            for name, values in after.items() if values[0] > before.get(name, (0,))[0]}


async def split(db, args):
    tx = db.transaction()
    await tx.start()
    baseline = await functions(db)
    start = perf_counter()
    envelope = json.loads(await db.fetchval(COMMAND, *args))
    row = {"command": ms(start)}
    require(envelope["result_payload"]["registration_code"] == "created", "new registration")
    # A backend may retain counters from earlier transactions until its next flush.
    immediate = await functions(db)
    row["immediate"] = delta(baseline, immediate)
    require(CHECK not in row["immediate"], "unexpected early check")
    for label, constraint in (
        ("card", "trg_cards_box_card_consistency"),
        ("membership", "trg_box_card_memberships_box_card_consistency"),
        ("remaining", "ALL"),
    ):
        start = perf_counter()
        await db.execute(f"SET CONSTRAINTS {constraint} IMMEDIATE")
        row[label] = ms(start)
    row["deferred"] = delta(immediate, await functions(db))
    require(row["deferred"][CHECK][0] == 2, "expected two consistency checks")
    start = perf_counter()
    await tx.commit()
    row["commit_after_checks"] = ms(start)
    return row


async def plans(urls, name, args):
    # Instrument just this connection after collecting all timings.
    admin = await asyncpg.connect(dsn(urls["postgres"]))
    try:
        for setting in ("session_preload_libraries = 'auto_explain'",
                        "auto_explain.log_nested_statements = on", "auto_explain.log_analyze = on",
                        "auto_explain.log_buffers = on", "auto_explain.log_triggers = on",
                        "auto_explain.log_level = notice", "auto_explain.log_min_duration = 0"):
            await admin.execute(f"ALTER DATABASE {name} SET {setting}")
    finally:
        await admin.close()
    db = await asyncpg.connect(dsn(urls["runtime"]))
    nested, identity, lookups = [], [], []

    def capture(conn, message):
        sql = message.message
        if "Query Text:" in sql and "b.status='written_off'" in sql and "box_card_memberships m" in sql:
            nested.append(sql)
        if "Query Text:" in sql and "SELECT m.box_id FROM public.box_card_memberships m" in sql and "ANY(card_ids)" in sql:
            lookups.append(sql)
        if "Query Text:" in sql and "card_number=p_number" in sql and "FOR UPDATE" in sql:
            identity.append(sql)

    async def explain(sql, *values):
        return "\n".join(r[0] for r in await db.fetch("EXPLAIN (ANALYZE, BUFFERS) " + sql, *values))

    try:
        predicate = Path("migrations/sql/0076_box_card_violations.sql").read_text()
        db.add_log_listener(capture)
        tx = db.transaction()
        await tx.start()
        command = await explain(COMMAND, *args)
        await db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        await tx.rollback()
        db.remove_log_listener(capture)
        require(len(nested) == 2, "missing nested plans")
        require(len(lookups) == 2, "missing lock lookup plans")
        require(all("uq_card_one_active_box" in p and "Seq Scan on box_card_memberships" not in p
                    for p in nested + lookups), "non-local membership plan")
        check = await explain("SELECT EXISTS (" + predicate + ")")
        require(len(identity) == 1, "missing identity plan")
        box = await explain("""
            SELECT c.* FROM cards c JOIN box_card_memberships m ON m.card_id=c.id
            WHERE m.box_id=$1 AND m.removed_at IS NULL ORDER BY c.card_number
        """, args[1])
        sections = [("command", command), ("identity", identity[0]), ("box", box),
                    ("offline diagnostic", check), ("lookup 1", lookups[0]), ("lookup 2", lookups[1]),
                    ("nested 1", nested[0]), ("nested 2", nested[1])]
        return "\n\n".join(f"--- {label} ---\n{plan}" for label, plan in sections) + "\n"
    finally:
        await db.close()


async def probe(urls, name, jit, count, password):
    db = await asyncpg.connect(dsn(urls["runtime"]))
    try:
        settings = {key: await db.fetchval("SHOW " + key) for key in
                    ("jit", "jit_above_cost", "shared_buffers", "work_mem", "synchronous_commit")}
        require(settings["jit"] == jit, "JIT setting")
        require(await db.fetchval("SELECT current_user=session_user AND current_user='medarchive_runtime'"),
                "probe login")
        actor, box = await db.fetchrow("""
            SELECT u.id,b.id FROM users u JOIN boxes b ON b.origin_branch_id=u.branch_id
            WHERE u.username='lab-0' AND b.service_year=2025 AND b.status='active'
            ORDER BY b.box_number LIMIT 1
        """)
    finally:
        await db.close()
    profile = await http_series(urls, password, count == 200000 and jit == "off")

    def args():
        return actor, box, str(uuid4()), "Тест Синтетика", date(1990, 1, 1), uuid4()

    db = await asyncpg.connect(dsn(urls["runtime"]))
    try:
        await split(db, args())
        phases = [await split(db, args()) for _ in range(5)]
        require(await db.fetchval("SELECT count(*) FROM cards") == count + 17, "trace card count")
    finally:
        await db.close()
    return dict(settings=settings, http=profile, phases=phases), await plans(urls, name, args())


def report_json(result):
    # Keep raw samples lossless but group long numeric vectors for review.
    content = json.dumps(result, indent=2)
    compact = re.sub(r"\[[^\[\]{}]{1,140}\]", lambda m: json.dumps(json.loads(m[0])), content)

    def wrap(match):
        values = json.loads(match[0])
        return "[\n        " + ",\n        ".join(
            json.dumps(values[i:i+8])[1:-1] for i in range(0, len(values), 8)
        ) + "\n      ]"

    compact = re.sub(r"\[[\d.,\s]{141,}\]", wrap, compact)
    require(json.loads(compact) == result, "lossless report")
    return compact + "\n"


async def measure(urls, password, count, out):
    admin = await asyncpg.connect(dsn(urls["postgres"]))
    try:
        version = await admin.fetchval("SELECT version_num FROM alembic_version")
        require(version == "0076_local_consistency", "review instrumentation for new schema")
        triggers = await admin.fetch("""
            SELECT pg_get_triggerdef(oid) FROM pg_trigger
            WHERE tgfoid='medarchive_assert_box_card_consistency()'::regprocedure
            ORDER BY tgname
        """)
        initial = dict(await admin.fetchrow("""
            SELECT (SELECT count(*) FROM cards) cards, (SELECT count(*) FROM boxes) boxes,
                   (SELECT count(*) FROM users) users, (SELECT count(*) FROM branches) branches,
                   (SELECT count(*) FROM domain_events) events
        """))
        require(initial["cards"] == count and initial["branches"] == 20 and initial["users"] == 30
                and initial["boxes"] == max(100, count // 100), "fixture size")
        available = await admin.fetchval("SELECT pg_jit_available()")
    finally:
        await admin.close()
    for jit in (("off", "on") if available else ("off",)):
        print(f"Profiling {count} jit={jit}", flush=True)
        result = dict(schema=version, initial=initial, jit_available=available,
                      constraints=[t[0] for t in triggers])
        if count == 200000:
            load = await clone(urls, "load_" + jit, jit)
            db = await asyncpg.connect(dsn(load["runtime"]))
            try:
                require(await db.fetchval("SHOW jit") == jit, "load JIT setting")
            finally:
                await db.close()
            result["load"] = await exercise(load, password, count, 5, raw=True)
            require(result["load"]["overall"]["n"] == 185 and
                    result["load"]["totals"]["events"] == 418610, "reference workload")
        extended = await clone(urls, "extended_" + jit, jit)
        result["extended"] = await exercise(extended, password, count, 100, raw=True)
        require(result["extended"]["overall"]["n"] == 3510 and
                result["extended"]["totals"]["events"] == initial["events"] + 1000, "extended workload")
        name = "trace_" + jit
        trace = await clone(urls, name, jit)
        profile, plans_text = await probe(trace, name, jit, count, password)
        result.update(profile)
        with (out / f"{count}-{jit}.json").open("x") as stream:
            stream.write(report_json(result))
        with (out / f"{count}-{jit}.txt").open("x") as stream:
            for line in plans_text.splitlines():
                print(line.rstrip(), file=stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cards", type=int, nargs="+", choices=(1000, 10000, 50000, 200000),
                        default=[1000, 10000, 50000, 200000])
    args = parser.parse_args()
    args.out.mkdir()
    for count in args.cards:
        with cluster() as (root, urls, env):
            password = asyncio.run(seed(urls, count, root, env))
            asyncio.run(measure(urls, password, count, args.out))
