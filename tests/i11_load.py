"""I11 synthetic workload. Invoke from repository root with python -m tests.i11_load."""
import argparse
import platform
import resource
from collections import Counter, defaultdict
from pathlib import Path
import asyncio
import subprocess
from io import BytesIO
import json
import os
import secrets
import time
from uuid import uuid4

import asyncpg
import httpx
import uvicorn

from medarchive.config import Config
from medarchive.main import create_app
from sqlalchemy import text

from medarchive.adapters.postgresql.database import Database
from medarchive.cli import create_first_admin
from medarchive.services.auth_service import AuthService
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_bootstrap import ensure_system_locations
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.migrations.p00_catalog import require


async def directory(urls):
    password = secrets.token_urlsafe(24)
    os.environ["MEDARCHIVE_DATABASE_URL"] = urls["postgres"]
    await create_first_admin("lab-admin", "Администратор Тест", secrets.token_hex(20))
    os.environ["MEDARCHIVE_DATABASE_URL"] = urls["runtime"]
    db = Database(urls["runtime"])
    workers = []
    try:
        async with db.transaction() as s:
            require(await s.scalar(text("SELECT current_user=session_user AND current_user='medarchive_runtime'")),
                    "runtime identity")
            await ensure_system_locations(s)
            admin = await s.scalar(text("SELECT id FROM users WHERE username='lab-admin'"))
            service = PostgreSQLAdminService(s)
            hashed = AuthService(secrets.token_hex(32)).hash_password(password)
            await service.create_courier(full_name="Тест Курьер", actor_id=admin)
            courier = await s.scalar(text("SELECT id FROM couriers"))
            archive = await s.scalar(text("SELECT id FROM locations WHERE kind='archive'"))
            for i in range(29):
                branch = None
                if i < 20:
                    branch = await service.create_branch(code=f"L{i:02}", name=f"Тест филиал {i}", actor_id=admin)
                user = await service.create_user(username=f"lab-{i}", full_name=f"Оператор Тест {i}",
                    role="branch" if branch else "archive" if i < 25 else "central_office",
                    branch_id=branch.id if branch else None, password_hash=hashed, actor_id=admin)
                if i == 20:
                    receiver = user.id
                if branch:
                    await service.set_permission(user.id, code="history_view", enabled=True, actor_id=admin)
                    location = await s.scalar(text("SELECT id FROM locations WHERE branch_id=:b"), {"b": branch.id})
                    workers.append((user.id, location))

        return password, workers, courier, archive, receiver
    finally:
        await db.close()


async def populate(runtime, jobs, actors):
    workers, courier, archive, receiver = actors
    db = Database(runtime)
    try:
        for i, year, base, offset, size in jobs:
            actor, location = workers[i]
            async with db.transaction() as s:
                box = await PostgreSQLShipmentWorkflow(s).create_box(
                    location_id=location, actor_id=actor, service_year=year)
                created = await s.scalar(text("""
                    WITH input AS MATERIALIZED (
                      SELECT n, gen_random_uuid() AS k FROM generate_series(
                        CAST(:first AS integer), CAST(:last AS integer)) n
                    )
                    SELECT count(*) FROM input WHERE public.medarchive_register_card_command(
                      :actor,:box,'LAB-'||n,'Тестов'||n||' Синтетика',
                      date '1950-01-01'+(n%18000),NULL,'medical_system_qr',false,k,k)
                      #>> '{result_payload,registration_code}' = 'created'
                """), dict(first=base, last=base+size-1, actor=actor, box=box.id))
                require(created == size, "card registration")
            if offset == 0 and year < 2025:
                async with db.transaction() as s:
                    flow = PostgreSQLShipmentWorkflow(s)
                    shipment = await flow.create_draft(from_location_id=location, to_location_id=archive,
                                                       courier_id=courier, issued_by=actor)
                    await flow.add_box(shipment_id=shipment.id, box_id=box.id, actor_id=actor)
                async with db.transaction() as s:
                    await PostgreSQLShipmentWorkflow(s).hand_over(shipment_id=shipment.id, actor_id=actor)
                async with db.transaction() as s:
                    result = await PostgreSQLShipmentWorkflow(s).receive_box(
                        shipment_id=shipment.id, box_id=box.id, actor_id=receiver, actual_count=size)
                    require(result["accepted"], "receipt")
    finally:
        await db.close()


def dsn(url):
    return url.replace("postgresql+asyncpg:", "postgresql:")


async def seed(urls, count, root, env):
    """Assemble a disposable fixture by restoring committed independent histories.

    Each source is an exact clone of the same directory. Disjoint sequence
    ranges and UUIDs allow a lossless union of whole aggregates. No trigger
    toggles or hand-crafted domain rows. Restore indexes/FKs before use.
    """
    require(count >= 100 and count % 100 == 0, "20 branches x 5 years")
    password, *actors = await directory(urls)
    dump = root / "directory.dump"
    subprocess.run(["pg_dump", "-Fc", "-f", dump], check=True, env=env)
    master = await asyncpg.connect(dsn(urls["postgres"]).removesuffix("lab")+"postgres")
    await master.execute("CREATE DATABASE workload")
    target = dict(env, PGDATABASE="workload")
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-f",
                    "db/postgresql/provision-database.sql"], env=target, check=True)
    for section in ("pre-data", "data"):
        subprocess.run(["pg_restore", "-e", "-d", "workload", "--section", section, dump],
                       env=target, check=True)
    dest = await asyncpg.connect(dsn(urls["postgres"]).removesuffix("lab")+"workload")
    shared = await dest.fetch("SELECT command_id FROM command_ledger")
    keys = [row[0] for row in shared]
    require(not await dest.fetchval("SELECT count(*) FROM domain_events"), "unexpected seed events")
    jobs = []
    batch = count // 100
    for year in range(2021, 2026):
        for i in range(20):
            for offset in range(0, batch, 100):
                base = ((year - 2021) * 20 + i) * batch + offset
                jobs.append((i, year, base, offset, min(batch-offset, 100)))

    sequences = ["medarchive_box_number_seq", "domain_events_id_seq", "shipments_shipment_number_seq"]
    tables = ["cards", "boxes", "box_card_memberships", "shipments", "shipment_cards",
              "shipment_boxes", "domain_events", "command_ledger"]
    start = time.monotonic()
    for part in range(0, len(jobs), 4):
        await master.execute("CREATE DATABASE segment TEMPLATE lab")
        db = await asyncpg.connect(dsn(urls["postgres"]).removesuffix("lab")+"segment")
        for seq in sequences:
            await db.fetchval("SELECT setval($1::regclass,$2,false)", seq, part * 1000 + 1)
        await populate(urls["runtime"].removesuffix("lab")+"segment", jobs[part:part+4], actors)
        async with dest.transaction():
            for table in tables:
                stream = BytesIO()
                if table == "command_ledger":
                    await db.copy_from_query("SELECT * FROM command_ledger WHERE command_id <> ALL($1::uuid[])",
                                             keys, output=stream, format="binary")
                else:
                    await db.copy_from_table(table, output=stream, format="binary")
                stream.seek(0)
                await dest.copy_to_table(table, source=stream, format="binary")
            for seq in sequences:
                value = await db.fetchval(f"SELECT last_value FROM {seq}")
                await dest.fetchval("SELECT setval($1::regclass,$2)", seq, value)
        await db.close()
        await master.execute("DROP DATABASE segment")
        if part % 40 == 0:
            print(f"seeded batch {part+4}/{len(jobs)} in {time.monotonic()-start:.1f}s", flush=True)
    subprocess.run(["pg_restore", "-e", "-d", "workload", "--section", "post-data", dump],
                   env=target, check=True)
    await dest.execute("ANALYZE")
    await dest.close()
    await master.close()
    urls.update({r: url.removesuffix("lab")+"workload" for r, url in urls.items()})
    env["PGDATABASE"] = "workload"
    os.environ["MEDARCHIVE_DATABASE_URL"] = urls["runtime"]
    return password


def percentiles(values):
    ordered = sorted(values)
    return dict(n=len(values), **{f"p{p}_ms": round(ordered[(p*len(values)-1)//100], 2)
                                 for p in (50, 95, 99)})


async def exercise(urls, password, count, rounds, *, raw=False, warmup=0):
    conn = await asyncpg.connect(dsn(urls["runtime"]))
    try:
        require(await conn.fetchval("SELECT session_user=current_user AND current_user='medarchive_runtime'"),
                "unexpected HTTP database login")
        require(await conn.fetchval("SELECT count(*) FROM cards") == count, "card population")
        users = await conn.fetch("""
            SELECT u.username, sample.* FROM users u CROSS JOIN LATERAL (
                SELECT c.id, c.card_number, c.full_name, m.box_id FROM cards c
                JOIN box_card_memberships m ON m.card_id=c.id AND m.removed_at IS NULL
                WHERE c.origin_branch_id=u.branch_id AND c.service_year=2025
                ORDER BY c.card_number LIMIT 1
            ) sample WHERE username IN ('lab-0','lab-1','lab-2','lab-3','lab-4') ORDER BY username
        """)
        require(len(users) == 5, "five authorized users")
        version = await conn.fetchval("SHOW server_version")
        database = {name: await conn.fetchval("SHOW " + name)
                    for name in ("max_locks_per_transaction", "max_connections",
                                 "shared_buffers", "jit")}
        database["jit_available"] = await conn.fetchval("SELECT pg_jit_available()")
    finally:
        await conn.close()
    config = Config(database_url=urls["runtime"], environment="production", secret_key=secrets.token_hex(32),
                    transport="http", cookie_secure=False)
    server = uvicorn.Server(uvicorn.Config(create_app(config), host="127.0.0.1", port=0,
                                           access_log=False, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        require(not task.done(), "server failed to start")
        await asyncio.sleep(.02)
    base = "http://127.0.0.1:" + str(server.servers[0].sockets[0].getsockname()[1])
    samples, warmup_samples, errors = defaultdict(list), defaultdict(list), Counter()
    barrier = asyncio.Barrier(5)
    keys = []
    phase = {"measure_started_monotonic": None, "measure_started_epoch": None}

    async def worker(user):
        async with httpx.AsyncClient(base_url=base, timeout=120, trust_env=False,
                                     headers={"Origin": base}) as client:
            async def measure(label, path, status=200, data=None, marker=None, bucket=samples):
                before = time.monotonic()
                try:
                    r = await client.request("GET" if data is None else "POST", path, data=data)
                    if r.status_code != status or (marker and marker not in r.text):
                        errors[f"{label}:{r.status_code}"] += 1
                except httpx.HTTPError as error:
                    errors[f"{label}:{type(error).__name__}"] += 1
                finally:
                    bucket[label].append(1000 * (time.monotonic()-before))

            async def do_round(n, bucket):
                for label, path, status, data, marker in (
                    ("search", "/search/results", 200, {"query": user["full_name"]}, user["card_number"]),
                    ("packing", "/packing", 200, None, None),
                    ("shipments", "/shipments", 200, None, None),
                    ("history", f"/history/card/{user['id']}", 200, None, None),
                    ("denied", "/central/custody", 403, None, None),
                ):
                    await measure(label, path, status, data, marker, bucket=bucket)
                key = uuid4()
                keys.append(key)
                payload = dict(version=1, card_number=f"NEW-{user['username']}-{n}",
                               full_name=f"Синтетика Тест {n}", birth_date="1990-01-01")
                form = dict(command_id=str(key), box_id=str(user["box_id"]), qr_payload=json.dumps(payload))
                for label in ("scan", "replay"):
                    await measure(label, "/packing/scan-card", 303, form, bucket=bucket)

            await measure("login", "/login", 303, {"username": user["username"], "password": password})
            for n in range(-warmup, 0):
                await do_round(n, warmup_samples)
            await asyncio.wait_for(barrier.wait(), 150)
            require("session" in client.cookies, "login failed")
            if phase["measure_started_monotonic"] is None:
                phase["measure_started_monotonic"] = time.monotonic()
                phase["measure_started_epoch"] = time.time()
            for n in range(rounds):
                await do_round(n, samples)
            await measure("logout", "/logout", 303, {})

    exercise_started_epoch = time.time()
    start, cpu = time.monotonic(), time.process_time()
    try:
        await asyncio.gather(*(worker(user) for user in users))
    finally:
        finished = time.monotonic()
        finished_epoch = time.time()
        elapsed = finished - start
        measured = (finished - phase["measure_started_monotonic"]
                    if phase["measure_started_monotonic"] is not None else elapsed)
        cpu = time.process_time()-cpu
        server.should_exit = True
        await task
    observer = await asyncpg.connect(dsn(urls["postgres"]))
    try:
        totals = dict(await observer.fetchrow("""
            SELECT (SELECT count(*) FROM cards) cards,
                   (SELECT count(*) FROM domain_events) events,
                   (SELECT count(*) FROM shipments WHERE status='received') received,
                   (SELECT count(*) FROM command_ledger WHERE command_type='register_card') registrations,
                   (SELECT count(*) FROM command_ledger WHERE command_id=ANY($1::uuid[])) committed,
                   (SELECT count(*) FROM box_card_memberships WHERE removed_at IS NULL) memberships,
                   (SELECT count(*) FROM domain_events WHERE event_type='card.registered_from_medical_system_qr') qr,
                   (SELECT count(*) FROM domain_events WHERE event_type='card.added_to_box') packed,
                   (SELECT count(*) FROM box_card_memberships m JOIN boxes b ON b.id=m.box_id
                    JOIN cards c ON c.id=m.card_id WHERE m.removed_at IS NULL AND
                    (b.current_location_id IS DISTINCT FROM c.current_location_id
                     OR c.service_year<>b.service_year OR c.origin_branch_id<>b.origin_branch_id)) inconsistent,
                   pg_database_size(current_database()) db_bytes
        """, keys))
    finally:
        await observer.close()
    total_rounds = rounds + warmup
    expected = count + 5*total_rounds
    ok = (totals["committed"] == 5*total_rounds and totals["received"] == 80 and not totals["inconsistent"]
          and all(totals[k] == expected for k in ("cards", "registrations", "memberships", "qr", "packed")))
    values = sum(samples.values(), [])
    result = dict(postgres=version, database=database, python=platform.python_version(), system=platform.platform(),
                  initial_cards=count, users=5, rounds=rounds, warmup_rounds=warmup, seconds=elapsed,
                  measured_seconds=measured, exercise_started_epoch=exercise_started_epoch,
                  measure_started_epoch=phase["measure_started_epoch"], finished_epoch=finished_epoch,
                  requests_per_second=len(values)/elapsed,
                  requests_per_second_measured=len(values)/measured,
                  errors=dict(errors), integrity=ok, totals=totals,
                  client_server_cpu_seconds=cpu, peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                  overall=percentiles(values), operations={k: percentiles(v) for k,v in samples.items()})
    if warmup:
        warm_values = sum(warmup_samples.values(), [])
        result["warmup_overall"] = percentiles(warm_values)
        result["warmup_operations"] = {k: percentiles(v) for k, v in warmup_samples.items()}
    for name in ("cpu.max", "memory.max"):
        path = Path("/sys/fs/cgroup") / name
        if path.exists():
            result[name] = path.read_text().strip()
    print(json.dumps(result), flush=True)
    require(ok and not errors, "load errors or integrity failure")
    if raw:
        result["samples_ms"] = {name: list(values) for name, values in samples.items()}
        if warmup:
            result["warmup_samples_ms"] = {name: list(values)
                                            for name, values in warmup_samples.items()}
    return result


def benchmark(root, urls, env, password, count, rounds, *, raw=False, warmup=0):
    from tests.i11_recovery import recover

    result = asyncio.run(exercise(urls, password, count, rounds, raw=raw, warmup=warmup))
    result["recovery"] = [recover(root, urls, env, password, mode) for mode in ("plaintext", "age")]
    return result


if __name__ == "__main__":
    from tests.i11_lab import cluster

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", default=5, type=int)
    parser.add_argument("--warmup", default=0, type=int)
    parser.add_argument("--locks", default=64, type=int)
    parser.add_argument("--samples", action="store_true")
    parser.add_argument("--no-recovery", action="store_true")
    parser.add_argument("--proxy-check", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    require(args.rounds > 0 and args.warmup >= 0, "positive rounds required")
    with cluster(locks=args.locks) as (root, urls, env):
        password = asyncio.run(seed(urls, 200000, root, env))
        if args.no_recovery:
            result = asyncio.run(exercise(urls, password, 200000, args.rounds,
                                          raw=args.samples, warmup=args.warmup))
        else:
            result = benchmark(root, urls, env, password, 200000, args.rounds,
                               raw=args.samples, warmup=args.warmup)
        if args.proxy_check:
            from tests.i11_proxy import proxy_check
            asyncio.run(proxy_check(root, urls["runtime"], password, False))
            result["proxy_check"] = "ok"
        with args.report.open("x") as stream:
            json.dump(result, stream, indent=2)
