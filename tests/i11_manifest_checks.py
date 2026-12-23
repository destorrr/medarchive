"""Differential replay, locking and upgrade checks for FIX-02. Disposable PG16 only."""

import asyncio
import json
import sys
from uuid import uuid4

import asyncpg
import pytest

from tests.i11_bulk import loose
from tests.i11_consistency import blocked, session, snapshot
from tests.i11_lab import empty_cluster, provision_reference, run
from tests.i11_load import directory
from tests.i11_manifests import BASE, draft, fixture
from tests.migrations.check_i11_concurrency import race_snapshot
from tests.migrations.check_p00 import command
from tests.migrations.consistency import verify_consistency
from tests.migrations.p00_catalog import require

ADD = """INSERT INTO shipment_cards(shipment_id,box_id,card_id)
    SELECT sb.shipment_id,m.box_id,m.card_id FROM shipment_boxes sb
    JOIN box_card_memberships m ON m.box_id=sb.box_id AND m.removed_at IS NULL
    WHERE sb.shipment_id=$1 ORDER BY m.card_id"""
PART = ADD + " LIMIT 1"
CLEAR = "DELETE FROM shipment_cards WHERE shipment_id=$1"
REMOVE = CLEAR + " AND card_id=(SELECT min(card_id::text)::uuid FROM shipment_cards WHERE shipment_id=$1)"
NAMED = "SET CONSTRAINTS trg_shipment_cards_rehearsal_manifest "
NOW = "SET CONSTRAINTS ALL IMMEDIATE"
DEFERRED = "SET CONSTRAINTS ALL DEFERRED"
CARD_OK = "UPDATE cards SET updated_at=now() WHERE id=$1"
CARD_BAD = "UPDATE cards SET status='inactive' WHERE id=$1"
CARD_FIX = "UPDATE cards SET status='active' WHERE id=$1"
ITEM_OK = "UPDATE archive_request_items SET updated_at=now() WHERE id=$1"
ITEM_BAD = "UPDATE archive_request_items SET status='completed' WHERE id=$1"
ITEM_FIX = "UPDATE archive_request_items SET status='issued_pending_receipt' WHERE id=$1"
CARD_NAMED = "SET CONSTRAINTS trg_cards_rehearsal_manifest IMMEDIATE"
P09_NAMED = "SET CONSTRAINTS trg_p09_manifest_consistency IMMEDIATE"
PARENT_NAMED = "SET CONSTRAINTS trg_rehearsal_parent_fulfillment IMMEDIATE"
RESERVATION_NAMED = "SET CONSTRAINTS trg_target_request_consistency IMMEDIATE"
BOX_NAMED = "SET CONSTRAINTS trg_cards_box_card_consistency IMMEDIATE"


async def linked_issue(db, c, worker, courier, archive, receiver):
    """A P09 request whose loose cards are in transit to the originating unit."""
    actor, location = worker
    cards = await loose(db, location, 2, destination=archive)
    result = await command(c, "grouped_draft", actor, "create", None, cards)
    rid = result["request_id"]
    await command(c, "grouped_draft", actor, "submit", rid, [])
    await command(c, "grouped_process", receiver, "start", rid, None, None, "")
    items = await db.fetchval("SELECT array_agg(id ORDER BY id) FROM archive_request_items WHERE request_id=$1", rid)
    await command(c, "grouped_found", receiver, rid, items)
    result = await command(c, "grouped_fulfill", receiver, "create", rid, None, courier)
    sid = result["shipment_id"]
    await command(c, "grouped_fulfill", receiver, "handover", None, sid, None)
    return sid


async def replay_sources(db, issues):
    """The same decisions on 0076 and 0077 for cards and archive_request_items."""
    cards, items = [], []
    for sid in issues:
        cards.append(await db.fetchval("SELECT array_agg(card_id ORDER BY card_id) FROM shipment_cards WHERE shipment_id=$1", sid))
        items.append(await db.fetchval("""SELECT array_agg(i.id ORDER BY i.id)
            FROM archive_request_items i JOIN shipments s ON s.request_id=i.request_id WHERE s.id=$1""", sid))
    c1, c2, i1, i2 = cards[0][0], cards[1][0], items[0][0], items[1][0]
    histories = {
        "cards_valid": [(CARD_OK, c1)],
        "cards_invalid": [(CARD_BAD, c1)],
        "cards_repair": [(CARD_BAD, c1), (CARD_FIX, c1)],
        "cards_named": [(CARD_OK, c1), (CARD_NAMED,)],
        "cards_named_invalid": [(CARD_BAD, c1), (CARD_NAMED,)],
        "cards_other_named": [(CARD_BAD, c1), (BOX_NAMED,)],
        "cards_after_immediate": [(CARD_OK, c1), (CARD_NAMED,), (CARD_BAD, c1)],
        "cards_immediate": [(NOW,), (CARD_BAD, c1)],
        "cards_deferred": [(NOW,), (DEFERRED,), (CARD_BAD, c1), (CARD_FIX, c1)],
        "cards_savepoint_check": [(CARD_OK, c1), ("SAVEPOINT s",), (NOW,), ("ROLLBACK TO s",), (CARD_BAD, c1)],
        "cards_savepoint_write": [(CARD_OK, c1), ("SAVEPOINT s",), (CARD_BAD, c1), ("ROLLBACK TO s",)],
        "cards_two_same": [(CARD_OK, c1), (CARD_OK, cards[0][1])],
        "cards_two_same_bad": [(CARD_OK, c1), (CARD_BAD, cards[0][1])],
        "cards_two_shipments": [(CARD_OK, c1), (CARD_OK, c2)],
        "cards_two_shipments_bad": [(CARD_OK, c1), (CARD_BAD, c2)],
        "items_valid": [(ITEM_OK, i1)],
        "items_invalid": [(ITEM_BAD, i1)],
        "items_repair": [(ITEM_BAD, i1), (ITEM_FIX, i1)],
        "items_named_p09": [(ITEM_OK, i1), (P09_NAMED,)],
        "items_named_p09_invalid": [(ITEM_BAD, i1), (P09_NAMED,)],
        "items_named_parent": [(ITEM_BAD, i1), (PARENT_NAMED,)],
        "items_named_reservation": [(ITEM_BAD, i1), (RESERVATION_NAMED,)],
        "items_other_named": [(ITEM_BAD, i1), (CARD_NAMED,)],
        "items_after_immediate": [(ITEM_OK, i1), (P09_NAMED,), (ITEM_BAD, i1)],
        "items_immediate": [(NOW,), (ITEM_BAD, i1)],
        "items_deferred": [(NOW,), (DEFERRED,), (ITEM_BAD, i1), (ITEM_FIX, i1)],
        "items_savepoint_check": [(ITEM_OK, i1), ("SAVEPOINT s",), (NOW,), ("ROLLBACK TO s",), (ITEM_BAD, i1)],
        "items_savepoint_write": [(ITEM_OK, i1), ("SAVEPOINT s",), (ITEM_BAD, i1), ("ROLLBACK TO s",)],
        "items_two_same": [(ITEM_OK, i1), (ITEM_OK, items[0][1])],
        "items_two_same_bad": [(ITEM_OK, i1), (ITEM_BAD, items[0][1])],
        "items_two_shipments": [(ITEM_OK, i1), (ITEM_OK, i2)],
        "items_two_shipments_bad": [(ITEM_OK, i1), (ITEM_BAD, i2)],
        "mixed_sources": [(CARD_OK, c1), (ITEM_OK, i1)],
        "mixed_sources_bad": [(CARD_OK, c1), (ITEM_BAD, i1)],
    }
    outcomes = {}
    for case, statements in histories.items():
        await db.execute("BEGIN")
        try:
            for step, statement in enumerate([*statements, (NOW,)], 1):
                await db.execute(*statement)
            outcomes[case] = "ok"
        except asyncpg.CheckViolationError as exc:
            outcomes[case] = [step, exc.sqlstate, exc.message]
        finally:
            await db.execute("ROLLBACK")
    require({k for k, v in outcomes.items() if v == "ok"} == {
        "cards_valid", "cards_repair", "cards_named", "cards_deferred", "cards_savepoint_write",
        "cards_two_same", "cards_two_shipments",
        "items_valid", "items_repair", "items_named_p09", "items_deferred", "items_savepoint_write",
        "items_two_same", "items_two_shipments", "mixed_sources",
    }, "unexpected source decisions")
    return outcomes


async def replay(db, a, b):
    histories = {
        "valid": [(ADD, a)],
        "partial": [(PART, a)],
        "repair": [(PART, a), (CLEAR, a)],
        "delete": [(ADD, a), (REMOVE, a)],
        "two": [(ADD, a), (ADD, b)],
        "second": [(ADD, a), (PART, b)],
        "other_named": [(PART, a), ("SET CONSTRAINTS trg_p09_manifest_consistency IMMEDIATE",)],
        "named": [(PART, a), (NAMED + "IMMEDIATE",), (CLEAR, a)],
        "again": [(ADD, a), (NAMED + "IMMEDIATE",), (NAMED + "DEFERRED",), (REMOVE, a)],
        "immediate": [(NOW,), (ADD, a), (REMOVE, a)],
        "deferred": [(NOW,), ("SET CONSTRAINTS ALL DEFERRED",), (PART, a), (CLEAR, a)],
        "rollback_check": [(ADD, a), ("SAVEPOINT s",), (NOW,), ("ROLLBACK TO s",), (REMOVE, a)],
        "rollback_write": [(ADD, a), ("SAVEPOINT s",), (REMOVE, a), ("ROLLBACK TO s",)],
        "rollback_repair": [(PART, a), ("SAVEPOINT s",), (CLEAR, a), (NOW,), ("ROLLBACK TO s",)],
        "same_after_all": [(ADD, a), (NOW,), ("SET CONSTRAINTS ALL DEFERRED",), (REMOVE, a)],
        "changed_row": [(ADD, a), ("UPDATE shipment_cards SET box_id=box_id WHERE shipment_id=$1", a)],
    }
    outcomes = {}
    for case, statements in histories.items():
        await db.execute("BEGIN")
        try:
            for step, statement in enumerate([*statements, (NOW,)], 1):
                await db.execute(*statement)
            outcomes[case] = "ok"
        except asyncpg.CheckViolationError as exc:
            outcomes[case] = [step, exc.sqlstate, exc.message]
        finally:
            await db.execute("ROLLBACK")
    require(
        {k for k, v in outcomes.items() if v == "ok"}
        == {"valid", "repair", "two", "deferred", "rollback_write", "changed_row"},
        str(outcomes),
    )
    async with db.transaction():
        await db.execute(PART, a)
        await db.execute("SAVEPOINT before_check")
        with pytest.raises(asyncpg.CheckViolationError):
            await db.execute(NAMED + "IMMEDIATE")
        await db.execute("ROLLBACK TO before_check")
        await db.execute(CLEAR, a)
    return outcomes


async def migrate(urls, env, reject=None):
    p = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
        env=dict(env, MEDARCHIVE_MIGRATION_DATABASE_URL=urls["migrator"]),
        stderr=asyncio.subprocess.PIPE,
    )
    _, log = await p.communicate()
    if reject:
        require(p.returncode and reject in log, "invalid preflight")
    else:
        require(p.returncode == 0, "upgrade failed")


async def test_cutover(root, urls, env):
    _, workers, courier, archive, receiver = await directory(urls)
    async with session(urls) as db, session(urls, "runtime") as c:
        info = [await fixture(db, c, w, courier, archive, 4) for w in workers[:2]]
        a, b = [await draft(c, f) for f in info]
        issues = [await linked_issue(db, c, w, courier, archive, receiver) for w in workers[:2]]
        expected = await replay(db, a, b)
        expected_sources = await replay_sources(db, issues)
        before = await snapshot(db)
        # Rehearse a malformed restoration before post-data constraints exist.
        dump = root / "before.dump"
        run("pg_dump", "-Fc", "-d", "lab", "-f", dump, env=env)
        run("createdb", "previous", env=env)
        run(
            "psql",
            "-Xq",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            "previous",
            "-f",
            "db/postgresql/provision-database.sql",
            env=env,
        )
        run("pg_restore", "-e", "-d", "previous", dump, env=env)
        async with session(urls, database="previous") as previous:
            require(await snapshot(previous) == before, "0076 recovery mismatch")
            require(await replay(previous, a, b) == expected, "0076 recovery decisions")
            await previous.execute("GRANT EXECUTE ON FUNCTION medarchive_validate_cargo(uuid) TO PUBLIC")
            await migrate(
                {"migrator": urls["migrator"].removesuffix("lab") + "previous"},
                env,
                b"unexpected definition, owner, ACL or isolation",
            )
            require(
                await previous.fetchval("SELECT version_num FROM alembic_version") == BASE, "ACL preflight"
            )
        run("createdb", "dirty", env=env)
        run(
            "psql",
            "-Xq",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            "dirty",
            "-f",
            "db/postgresql/provision-database.sql",
            env=env,
        )
        for part in ("pre-data", "data", "post-data"):
            run("pg_restore", "-e", "-d", "dirty", "--section", part, dump, env=env)
            if part == "data":
                async with session(urls, database="dirty") as damaged:
                    await damaged.execute(PART, a)
        async with session(urls, database="dirty") as damaged:
            original = await snapshot(damaged)
            await migrate(
                {"migrator": urls["migrator"].removesuffix("lab") + "dirty"},
                env,
                b"Inconsistent box manifest",
            )
            require(await snapshot(damaged) == original, "dirty cutover changed data or catalog")

        await db.execute("BEGIN")
        await db.execute("SELECT FROM shipment_cards FOR UPDATE")
        task = asyncio.create_task(migrate(urls, env))
        async with asyncio.timeout(15):
            while not await db.fetchval("""SELECT EXISTS(SELECT FROM pg_locks WHERE NOT granted
                AND relation='shipment_cards'::regclass AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"""):
                if task.done():
                    await task
                    raise AssertionError("unprotected migration")
                await asyncio.sleep(0.01)
        await db.execute("COMMIT")
        await task
        after = await snapshot(db)
        for data in (before[1], after[1]):
            del data["alembic_version"]
        require(after[1].pop("manifest_pending")[0] == 0 and after[1] == before[1], "migration data")
        for cat in (before[0], after[0]):
            for f in cat["functions"]:
                if f["signature"] in {
                    "medarchive_validate_cargo(uuid)",
                    "medarchive_check_p09_manifest_deferred()",
                    "medarchive_rehearsal_validate_ordinary()",
                    "medarchive_check_target_request_deferred()",
                    "medarchive_rehearsal_parent_fulfillment()",
                }:
                    f.pop("definition_sha256")
        for section in before[0]:
            for row in before[0][section]:
                require(row in after[0][section], "unexpected catalog delta " + section)
        require(await replay(db, a, b) == expected, "differential mismatch")
        require(await replay_sources(db, issues) == expected_sources, "source differential mismatch")
        print(
            json.dumps(
                {
                    "recovery": BASE,
                    "acl_drift_rejected": True,
                    "preflight": "blocked unchanged",
                    "exclusive": True,
                    "comparison": expected,
                }
            ),
            flush=True,
        )
        for sql in (
            "SELECT * FROM manifest_pending",
            "DELETE FROM manifest_pending",
            "INSERT INTO manifest_pending VALUES(pg_current_xact_id(),'cards','test',gen_random_uuid())",
            "TRUNCATE manifest_pending",
            "CREATE TEMP TABLE manifest_pending(id integer)",
            "SELECT medarchive_mark_manifest()",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await c.execute(sql)
        async with session(urls) as other:
            for holder, waiter in ((db, other), (other, db)):
                for rollback in (True, False):
                    if not rollback:
                        await holder.execute(ADD, a)
                    await holder.execute("BEGIN")
                    await holder.execute(
                        ADD if rollback else "UPDATE shipment_cards SET box_id=box_id WHERE shipment_id=$1", a
                    )
                    async with asyncio.timeout(4):
                        async with waiter.transaction():
                            await waiter.execute(ADD, b)
                            await waiter.execute(NOW)
                            await waiter.execute(CLEAR, b)
                    # Invalid direct writer must wait and then see the final state.
                    with pytest.raises(asyncpg.CheckViolationError):
                        await blocked(
                            holder, waiter, waiter.execute(PART if rollback else REMOVE, a), rollback=rollback
                        )
                    await db.execute(CLEAR, a)
        actor = workers[0][0]
        key = uuid4()
        call = "SELECT medarchive_shipment_transport_command($1,'handover',$2,NULL,$3,$3)"
        unchanged = await race_snapshot(db)
        with pytest.raises(asyncpg.CheckViolationError):
            async with db.transaction():
                await db.execute("SET LOCAL ROLE medarchive_runtime")
                await db.execute(call, actor, a, key)
                await db.execute("RESET ROLE")
                await db.execute(PART, b)
        require(await race_snapshot(db) == unchanged, "partial effects after failed COMMIT")
        # Race a privileged partial manifest and the real command in both orders.
        await db.execute("BEGIN")
        await db.execute(PART, a)
        result = await blocked(db, c, c.fetchval(call, actor, a, key), rollback=True)
        saved = await race_snapshot(db)
        require(
            json.loads(result)["result_code"] == "success"
            and result == await c.fetchval(call, actor, a, key)
            and await race_snapshot(db) == saved,
            "C01 duplicate",
        )
        for rollback in (True, False):
            await c.execute("BEGIN")
            await command(c, "shipment_transport", workers[1][0], "handover", b, None)
            with pytest.raises(asyncpg.CheckViolationError):
                await blocked(c, db, db.execute(PART, b), rollback=rollback)
            require(
                await db.fetchval("SELECT status FROM shipments WHERE id=$1", b)
                == ("draft" if rollback else "in_transit"),
                "handover isolation",
            )
        async with session(urls, "runtime") as other:
            await c.execute("BEGIN")
            first = await command(c, "receive_box", receiver, b, info[1][-1][0], 2, False)
            second = await blocked(c, other, command(other, "receive_box", receiver, b, info[1][-1][1], 2, False))
            require(first["accepted"] and second["accepted"], "concurrent receipt")
        require(await db.fetchval("SELECT status FROM shipments WHERE id=$1", b) == "received",
                "concurrent receipts completed")
        await db.execute("SELECT medarchive_validate_target_manifest($1)", b)
        require(not await db.fetchval("SELECT EXISTS(SELECT * FROM manifest_pending)"),
                "pending after concurrent receipts")
        for box in info[0][-1]:
            await command(c, "receive_box", receiver, a, box, 2, False)
        box = info[0][-1][0]
        event = await db.fetchval(
            """SELECT id FROM domain_events WHERE aggregate_id=$1
            AND event_type='shipment.box_received' AND payload->>'box_id'=$2""",
            a,
            str(box),
        )
        await command(c, "shipment_discrepancy", receiver, "correct", a, box, None, "wrong_box", event)
        await command(c, "receive_box", receiver, a, box, 2, False)
        await db.execute("SELECT medarchive_validate_target_manifest(id) FROM shipments")
        with pytest.raises(asyncpg.CheckViolationError, match="Multiple effective box receipts"):
            async with db.transaction():
                await db.execute(
                    """INSERT INTO domain_events(event_type,aggregate_type,aggregate_id,
                        actor_user_id,occurred_at,payload,request_id)
                    SELECT event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload,request_id
                    FROM domain_events WHERE aggregate_id=$1 AND event_type='shipment.box_received'
                    AND payload->>'box_id'=$2 ORDER BY id DESC LIMIT 1""",
                    a,
                    str(box),
                )
                await db.execute("SELECT medarchive_validate_target_manifest($1)", a)
        await verify_consistency(db)
        require(not await db.fetchval("SELECT EXISTS(SELECT FROM manifest_pending)"), "stale keys")
        print(
            json.dumps(
                {
                    "acl_denials": 6,
                    "blocked": 4,
                    "command_conflicts": 3,
                    "independent": 4,
                    "rollback_tables": len(unchanged),
                    "replay": True,
                    "correction": True,
                    "double_receipt_rejected": True,
                    "verified": True,
                }
            )
        )


if __name__ == "__main__":
    with empty_cluster() as (root, passwords, env):
        urls = provision_reference("lab", passwords, env, revision=BASE)
        asyncio.run(test_cutover(root, urls, env))
