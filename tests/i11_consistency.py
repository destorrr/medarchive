"""I11-E03B. Only private PG16, generated identities and disposable restores."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import date
import json
import sys
from uuid import UUID, uuid4

import asyncpg
import pytest

from tests.i11_lab import empty_cluster, provision_reference, run
from tests.i11_load import directory, dsn
from tests.i11_performance import COMMAND
from tests.migrations.check_p00 import command, runtime_boundary
from tests.migrations.check_q15 import COMMANDS, MARKERS, create
from tests.migrations.consistency import VIOLATIONS, verify_consistency
from tests.migrations.p00_catalog import catalog, fingerprints, require

HEAD = "0076_local_consistency"
BASE = "0075_central_receipt"
CARD = "UPDATE public.cards SET service_year=2024 WHERE id=$1"
BOX = "UPDATE public.boxes SET service_year=2024 WHERE id=$1"
ADD = "INSERT INTO public.box_card_memberships(card_id,box_id) VALUES($1,$2)"
REMOVE = "UPDATE public.box_card_memberships SET removed_at=clock_timestamp() WHERE card_id=$1 AND removed_at IS NULL"
CHECK = "SET CONSTRAINTS ALL IMMEDIATE"


@asynccontextmanager
async def session(urls, role="postgres", database="lab"):
    db = await asyncpg.connect(dsn(urls[role]).removesuffix("lab") + database, command_timeout=20)
    try:
        if role == "migrator":
            await db.execute("SET ROLE medarchive_owner")
        require(await db.fetchval("SHOW transaction_isolation") == "read committed", "isolation")
        yield db
    finally:
        await db.close()


async def snapshot(db):
    async with db.transaction(isolation="repeatable_read", readonly=True):
        cat = await catalog(db, commands=COMMANDS, patches=MARKERS)
        return cat, await fingerprints(db, cat)


async def register(db, actor, box, number, key):
    return json.loads(await db.fetchval(COMMAND, actor, box, number, "Тест Синтетика", date(1990, 1, 1), key))


async def fixture(urls):
    _, workers, courier, archive, receiver = await directory(urls)
    actor, location = workers[0]
    async with session(urls, "runtime") as db:
        boxes = [UUID((await create(db, actor, location, 2025, uuid4()))["result_payload"]["box_id"])
                 for _ in range(5)]
        cards = []
        for i, box in enumerate(boxes[:3]):
            result = await register(db, actor, box, f"LAB-{i}", uuid4())
            cards.append(UUID(result["result_payload"]["card_id"]))
        await command(db, "pack", actor, None, boxes[2], [cards[2]], "remove", False)
    return (actor, location, courier, archive, receiver), boxes, cards


async def histories(db, boxes, cards):
    """Same committed inputs on both revisions. Check the decision at each boundary."""
    a, b, empty, *_ = boxes
    x, _, free = cards
    cases = {
        "card": [(CARD, x)],
        "box": [(BOX, a)],
        "writeoff": [("UPDATE boxes SET status='written_off' WHERE id=$1", a)],
        "wrong destination": [(BOX, empty), (REMOVE, x), (ADD, x, empty)],
        "bad transfer": [(REMOVE, x), (ADD, x, b), (CARD, x)],
        "early": [(CARD, x), (CHECK,), (BOX, a)],
        "immediate": [(CHECK,), (CARD, x)],
        "again": [(CARD, x), (BOX, a), (CHECK,), ("SET CONSTRAINTS ALL DEFERRED",),
                  ("UPDATE cards SET service_year=2025 WHERE id=$1", x)],
        "rollback fix": [(CARD, x), ("SAVEPOINT s",), (BOX, a), (CHECK,), ("ROLLBACK TO s",)],
        "savepoint": [("SAVEPOINT s",), (BOX, a), ("ROLLBACK TO s",), (CHECK,)],
        "repair": [(CARD, x), (BOX, a), (CHECK,), ("SET CONSTRAINTS ALL DEFERRED",),
                   ("UPDATE cards SET service_year=2025 WHERE id=$1", x),
                   ("UPDATE boxes SET service_year=2025 WHERE id=$1", a)],
        "transfer": [(REMOVE, x), (ADD, x, b), (BOX, a), (CHECK,), ("SET CONSTRAINTS ALL DEFERRED",),
                     (REMOVE, x), (ADD, x, empty), ("UPDATE boxes SET service_year=2025 WHERE id=$1", a)],
        "existing": [(ADD, free, a), (REMOVE, free)],
        "cycle": [("INSERT INTO box_cycles(box_id,cycle_number) VALUES($1,1)", a)],
        "card delete": [("DELETE FROM cards WHERE id=$1", free)],
        "box delete": [("DELETE FROM boxes WHERE id=$1", empty)],
        "same card after check": [(CHECK,), ("UPDATE cards SET updated_at=now() WHERE id=$1", x), (CARD, x)],
        "named check": [(BOX, a), ("SET CONSTRAINTS trg_boxes_box_card_consistency IMMEDIATE",)],
        "delete": [("DELETE FROM box_card_memberships WHERE card_id=$1", x)],
        "replace": [("UPDATE box_card_memberships SET box_id=$2 WHERE card_id=$1", x, b)],
    }
    outcomes = {}
    for name, commands in cases.items():
        await db.execute("BEGIN")
        step = 0
        try:
            for step, statement in enumerate(commands, 1):
                await db.execute(*statement)
            step += 1
            await db.execute(CHECK)
            outcomes[name] = "ok"
        except asyncpg.CheckViolationError as exc:
            outcomes[name] = [step, exc.sqlstate, exc.message]
        finally:
            await db.execute("ROLLBACK")
    require({k for k, v in outcomes.items() if v == "ok"} == {"savepoint", "repair", "transfer", "existing"},
            "unexpected decisions")
    # Real commit, including a failed immediate check rolled back to a savepoint.
    async with db.transaction():
        await db.execute(CARD, x)
        await db.execute("SAVEPOINT retry")
        with pytest.raises(asyncpg.CheckViolationError):
            await db.execute(CHECK)
        await db.execute("ROLLBACK TO retry")
        await db.execute("UPDATE cards SET service_year=2025 WHERE id=$1", x)
    with pytest.raises(asyncpg.CheckViolationError, match="Активный состав"):
        async with db.transaction():
            await db.execute(CARD, x)
    require(not await db.fetch(VIOLATIONS), "failed transaction leaked")
    return outcomes


async def blocked(holder, waiter, action, *, rollback=False):
    """Do not release the winner until the server confirms the dependency."""
    task = asyncio.create_task(action)
    try:
        async with asyncio.timeout(10):
            while not await holder.fetchval("SELECT pg_backend_pid()=ANY(pg_blocking_pids($1))",
                                            waiter.get_server_pid()):
                if task.done():
                    await task
                    raise AssertionError("no contention")
                await asyncio.sleep(.01)
        await holder.execute("ROLLBACK" if rollback else "COMMIT")
        return await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def skew(urls, boxes, cards, *, old=False):
    # FK KEY SHARE permits concurrent NO KEY UPDATE of an empty box.
    free, empty = cards[2], boxes[2]
    async with session(urls, "migrator") as a, session(urls, "migrator") as b:
        for first, last, rollback in [
            ((BOX, empty), (ADD, free, empty), False),
            ((ADD, free, empty), (BOX, empty), False),
            (("UPDATE boxes SET status='written_off' WHERE id=$1", empty), (ADD, free, empty), True),
        ]:
            await a.execute("BEGIN")
            await b.execute("BEGIN")
            await a.execute(*first)
            await b.execute(*last)
            await a.execute(CHECK)
            if old:
                await b.execute(CHECK)
                await a.execute("COMMIT")
                await b.execute("COMMIT")
                require(len(await a.fetch(VIOLATIONS)) == 1, "0075 skew not reproduced")
                return
            if rollback:
                await blocked(a, b, b.execute("COMMIT"), rollback=True)
                require(await a.execute(REMOVE, free) == "UPDATE 1", "waiter lost")
            else:
                with pytest.raises(asyncpg.CheckViolationError, match="Активный состав"):
                    await blocked(a, b, b.execute("COMMIT"))
                if first[0] == ADD:
                    await a.execute(REMOVE, free)
                else:
                    await a.execute(first[0].replace("2024", "2025"), first[1])
            await verify_consistency(a)

        # The unique card identity includes year. Here the FK itself may
        # wait earlier than the advisory lock. Check both commit orders.
        for first, last in [((CARD, free), (ADD, free, empty)), ((ADD, free, empty), (CARD, free))]:
            await a.execute("BEGIN")
            await a.execute(*first)
            await a.execute(CHECK)
            with pytest.raises(asyncpg.CheckViolationError, match="Активный состав"):
                await blocked(a, b, b.execute(*last))
            if first[0] == CARD:
                await a.execute("UPDATE cards SET service_year=2025 WHERE id=$1", free)
            else:
                await a.execute(REMOVE, free)

        # Existing pair: no common DML row, but both must serialize on the box.
        await a.execute("BEGIN")
        await a.execute("UPDATE cards SET updated_at=now() WHERE id=$1", cards[0])
        await a.execute(CHECK)
        await b.execute("BEGIN")
        await b.execute("UPDATE boxes SET updated_at=now() WHERE id=$1", boxes[0])
        await blocked(a, b, b.execute("COMMIT"))

        # Two different cards entering the same box. A stale transfer out of
        # that box must also observe the winner through the card key.
        await a.execute("BEGIN")
        await a.execute(ADD, free, empty)
        await a.execute(CHECK)
        await b.execute("BEGIN")
        await b.execute(REMOVE, cards[1])
        await b.execute(ADD, cards[1], empty)
        await blocked(a, b, b.execute("COMMIT"))
        await a.execute("BEGIN")
        await a.execute(REMOVE, free)
        await a.execute(ADD, free, boxes[3])
        await a.execute(CHECK)
        with pytest.raises(asyncpg.CheckViolationError):
            await blocked(a, b, b.execute(CARD, free))
        await verify_consistency(a)
        for isolation in ("repeatable_read", "serializable"):
            with pytest.raises(asyncpg.FeatureNotSupportedError):
                async with a.transaction(isolation=isolation):
                    await a.execute(REMOVE, free)
        await verify_consistency(a)


async def deadlock(urls, boxes, cards):
    # With early checks, opposing orders across separate statements can
    # deadlock. Deliberately form the cycle, then retry only the victim.
    async with session(urls, "migrator") as a, session(urls, "migrator") as b:
        statements = [
            ("UPDATE cards SET updated_at=now() WHERE id=$1", cards[:2]),
            ("UPDATE boxes SET updated_at=now() WHERE id=$1", [boxes[2], boxes[0]]),
        ]
        for db, (sql, keys) in zip((a, b), statements, strict=True):
            await db.execute("BEGIN")
            await db.execute(CHECK)
            await db.execute(sql, keys[0])
        barrier = asyncio.Barrier(2)

        async def finish(db, sql, keys):
            await barrier.wait()
            try:
                await db.execute(sql, keys[1])
                await db.execute("COMMIT")
                return "committed"
            except asyncpg.DeadlockDetectedError:
                await db.execute("ROLLBACK")
                async with db.transaction():
                    for key in keys:
                        await db.execute(sql, key)
                return "retried"

        outcomes = await asyncio.gather(finish(a, *statements[0]), finish(b, *statements[1]))
        require(sorted(outcomes) == ["committed", "retried"], "expected one 40P01 and retry")
        await verify_consistency(a)


async def runtime_races(urls, actors, boxes):
    actor, location, courier, archive, receiver = actors
    box, spare, _, _, retired = boxes
    async with (session(urls, "runtime") as a, session(urls, "runtime") as b, session(urls) as admin):
        await runtime_boundary(a)
        for sql in ("SET session_replication_role=replica", "ALTER TABLE cards DISABLE TRIGGER USER",
                    "UPDATE boxes SET status='written_off' WHERE false", "DELETE FROM box_card_memberships WHERE false"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await a.execute(sql)

        key = uuid4()
        args = actor, spare, "REPEAT", key
        before = await admin.fetchval("SELECT count(*) FROM domain_events")
        # A protected command followed by invalid privileged DML must lose
        # the registration, membership, ledger and events as one unit.
        with pytest.raises(asyncpg.CheckViolationError, match="Активный состав"):
            async with admin.transaction():
                await admin.execute("SET LOCAL ROLE medarchive_runtime")
                created = await register(admin, *args)
                await admin.execute("RESET ROLE")
                await admin.execute(CARD, UUID(created["result_payload"]["card_id"]))
        require(not await admin.fetchval("SELECT 1 FROM command_ledger WHERE command_id=$1", key)
                and not await admin.fetchval("SELECT 1 FROM cards WHERE card_number='REPEAT'")
                and await admin.fetchval("SELECT count(*) FROM domain_events") == before, "partial command")

        await a.execute("BEGIN")
        winner = await register(a, *args)
        require(winner["result_code"] == "success" and winner == await blocked(a, b, register(b, *args)),
                "C01 replay differs")
        require(await admin.fetchval("""
            SELECT (SELECT count(*) FROM command_ledger WHERE command_id=$1)=1
               AND (SELECT count(*) FROM cards WHERE card_number='REPEAT')=1
               AND (SELECT count(*) FROM domain_events WHERE aggregate_id=$2)=2
               AND (SELECT count(*) FROM box_card_memberships WHERE card_id=$2)=1
        """, key, UUID(winner["result_payload"]["card_id"])), "duplicate effects")

        await a.execute("BEGIN")
        outcome = json.loads(await a.fetchval("SELECT medarchive_box_writeoff($1,$2,$3,$3)",
                                              actor, retired, uuid4()))
        refused = await blocked(a, b, register(b, actor, retired, "RETIRED", uuid4()))
        require(outcome["result_code"] == "success" and refused["result_code"] == "box"
                and not await admin.fetchval("SELECT 1 FROM cards WHERE card_number='RETIRED'"), "writeoff race")

        async def draft():
            payload = await command(a, "shipment_draft", actor, "create", None, location, archive, courier, [])
            sid = UUID(payload["shipment_id"])
            await command(a, "shipment_draft", actor, "add", sid, None, None, None, [box])
            return sid

        await command(a, "shipment_draft", actor, "cancel", await draft(), None, None, None, [])
        shipment = await draft()
        await a.execute("BEGIN")
        await command(a, "shipment_transport", actor, "handover", shipment, None)
        # Another actor in an independent session must wait on the shipment
        # and move both endpoints to the destination after handover commits.
        receipt = await blocked(a, b, command(b, "receive_box", receiver, shipment, box, 1, False))
        require(receipt["accepted"] and await admin.fetchval("""
            SELECT c.current_location_id=$2 AND b.current_location_id=$2 AND b.current_shipment_id IS NULL
              AND c.current_shipment_id IS NULL FROM boxes b JOIN box_card_memberships m ON b.id=m.box_id
              JOIN cards c ON m.card_id=c.id WHERE b.id=$1 AND m.removed_at IS NULL
        """, box, archive), "concurrent handover/receipt")
        await verify_consistency(admin)


def restore(env, archive, database, *, corrupt=None):
    run("createdb", "--template=template0", database, env=env)
    psql = ("psql", "-Xqw", "-v", "ON_ERROR_STOP=1", "-d", database)
    run(*psql, "-f", "db/postgresql/provision-database.sql", env=env)
    if corrupt is None:
        run("pg_restore", "-e", "--single-transaction", "-d", database, archive, env=env)
        return
    # Simulate damaged data during archive recovery, before post-data DDL.
    for section in ("pre-data", "data"):
        run("pg_restore", "-e", "-d", database, "--section", section, archive, env=env)
    run(*psql, "-c", f"UPDATE cards SET service_year=2024 WHERE id='{corrupt}'", env=env)
    run("pg_restore", "-e", "-d", database, "--section", "post-data", archive, env=env)


async def upgrade(urls, env, *, reject=False):
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", "upgrade", HEAD,
        env=dict(env, MEDARCHIVE_MIGRATION_DATABASE_URL=urls["migrator"]),
        stderr=asyncio.subprocess.PIPE)
    _, log = await process.communicate()
    if reject:
        require(process.returncode and b"0076 blocked by inconsistent active box memberships" in log,
                "dirty upgrade did not stop at preflight")
    else:
        require(process.returncode == 0, "upgrade failed")


async def exercise(root, credentials, env, urls):
    actors, boxes, cards = await fixture(urls)
    archive = root / "0075.dump"
    backup_env = dict(env, PGUSER="medarchive_backup", PGPASSWORD=credentials["backup"])
    await skew(urls, boxes, cards, old=True)
    async with session(urls) as db:
        dirty = await snapshot(db)
        with pytest.raises(asyncpg.CheckViolationError, match="Активный состав"):
            await db.execute("UPDATE boxes SET updated_at=now() WHERE id=$1", boxes[0])
        await upgrade(urls, env, reject=True)
        require(await snapshot(db) == dirty, "failed upgrade changed data or catalog")
        await db.execute("UPDATE boxes SET service_year=2025 WHERE id=$1", boxes[2])
        await db.execute(REMOVE, cards[2])
        require(not await db.fetch(VIOLATIONS), "fixture not repaired")
        run("pg_dump", "-Fc", "-f", archive, "lab", env=backup_env)
        source = await snapshot(db)
        before = deepcopy(source)
        # Observe exclusive cutover waiting for an existing writer.
        await db.execute("BEGIN")
        await db.execute("UPDATE public.boxes SET updated_at=updated_at WHERE id=$1", boxes[0])
        await db.execute(CHECK)
        task = asyncio.create_task(upgrade(urls, env))
        async with asyncio.timeout(15):
            while not await db.fetchval("""
                SELECT EXISTS (SELECT FROM pg_locks WHERE relation='boxes'::regclass
                  AND mode='AccessExclusiveLock' AND NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
            """):
                if task.done():
                    await task
                    raise AssertionError("migration did not wait")
                await asyncio.sleep(.01)
        await db.execute("COMMIT")
        await task
        require(await db.fetchval("SELECT version_num FROM alembic_version") == HEAD, "upgrade head")
        await verify_consistency(db)
        after = await snapshot(db)
        for cat, data in (before, after):
            del data["alembic_version"]
            routine, = [f for f in cat["functions"] if f["signature"] == "medarchive_assert_box_card_consistency()"]
            del routine["definition_sha256"], routine["settings"]
        require(before == after, "upgrade changed other objects, owner, ACL or rows")

    restore(env, archive, "previous")
    async with session(urls, database="previous") as previous:
        require(await snapshot(previous) == source and not await previous.fetch(VIOLATIONS), "rollback mismatch")
    async with session(urls, "migrator", "previous") as previous:
        decisions = await histories(previous, boxes, cards)
    async with session(urls, "runtime", "previous") as db:
        await runtime_boundary(db)
        require((await register(db, actors[0], boxes[1], "DR", uuid4()))["result_code"] == "success", "DR")
    async with session(urls, "migrator") as db:
        require(await histories(db, boxes, cards) == decisions, "0075 and 0076 decisions differ")
    print("0075 skew, rejection, cutover, backup restore and differential decisions OK", len(decisions))

    damaged = root / "0076.dump"
    run("pg_dump", "-Fc", "-f", damaged, "lab", env=backup_env)
    restore(env, damaged, "damaged", corrupt=cards[0])
    async with session(urls, "runtime", "damaged") as db, session(urls, database="damaged") as admin:
        require((await register(db, actors[0], boxes[1], "P03", uuid4()))["result_code"] == "success", "P03")
        bad, = await admin.fetch(VIOLATIONS)
        require(bad["card_id"] == cards[0], "P03 diagnosis")
        with pytest.raises(RuntimeError, match="inconsistent active memberships"):
            await verify_consistency(admin)
        with pytest.raises(asyncpg.CheckViolationError, match="Активный состав"):
            await admin.execute("UPDATE boxes SET updated_at=now() WHERE id=$1", boxes[0])

    # Retain the exact 0075 -> 0076 comparison and exercise the same data
    # and concurrent writers again on the current revision.
    restore(env, damaged, "copylab")
    candidate = {r: url.removesuffix("lab")+"copylab" for r, url in urls.items()}
    run(sys.executable, "-m", "alembic", "upgrade", "head",
        env=dict(env, MEDARCHIVE_MIGRATION_DATABASE_URL=candidate["migrator"]))
    async with session(candidate, "migrator") as db:
        require(await histories(db, boxes, cards) == decisions, "current revision decisions differ")
    updated = root / "current.dump"
    run("pg_dump", "-Fc", "-f", updated, "copylab", env=backup_env)
    restore(env, updated, "current_damaged", corrupt=cards[0])
    async with session(urls, "runtime", "current_damaged") as db, session(urls, database="current_damaged") as admin:
        require((await register(db, actors[0], boxes[1], "P03", uuid4()))["result_code"] == "success", "P03")
        bad, = await admin.fetch(VIOLATIONS)
        require(bad["card_id"] == cards[0], "P03 diagnosis")
        with pytest.raises(RuntimeError, match="inconsistent active memberships"):
            await verify_consistency(admin)
    await skew(candidate, boxes, cards)
    await deadlock(candidate, boxes, cards)
    await runtime_races(candidate, actors, boxes)
    print("0077 P03, differential decisions, skew, deadlock, writeoff, transport and ACL OK", len(decisions))

    await skew(urls, boxes, cards)
    await deadlock(urls, boxes, cards)
    await runtime_races(urls, actors, boxes)
    print("0076 P03, independent writers, rollback, deadlock retry, C01, writeoff, transport and ACL OK")


if __name__ == "__main__":
    with empty_cluster() as (root, credentials, env):
        urls = provision_reference("lab", credentials, env, revision=BASE)
        asyncio.run(exercise(root, credentials, env, urls))
