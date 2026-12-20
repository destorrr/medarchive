"""Run only from the isolated P06 launcher. No external credentials or dump files."""
import asyncio
import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy import text

from medarchive.adapters.postgresql.database import Database
from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_card_custody import PostgreSQLCardCustodyWorkflow
from medarchive.services.postgresql_dashboard_read import movement_series
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_responsibility import current_responsibilities
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow

from medarchive.main import create_app
from tests.migrations.check_q15 import COMMANDS, HEAD, MARKERS
from tests.migrations.check_p00 import runtime_boundary
from tests.migrations.p00_catalog import catalog, fingerprints, require


async def snapshot(url):
    conn = await asyncpg.connect(url)
    try:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            require(await conn.fetchval("SELECT version_num FROM alembic_version") == HEAD, "wrong revision")
            cat = await catalog(conn, commands=COMMANDS, patches=MARKERS)
            data = await fingerprints(conn, cat)
            for name in ("users", "boxes", "cards", "box_card_memberships", "domain_events",
                         "command_ledger", "admin_security_audit", "shipments", "shipment_cards",
                         "shipment_boxes", "archive_requests", "archive_request_items", "box_placements"):
                require(data[name][0] > 0, "missing " + name)
            return cat, data
    finally:
        await conn.close()


async def http_checks(passwords, box):
    app = create_app()
    paths = {"uat-admin": "/analytics", "uat-a": "/packing", "uat-b": "/packing",
             "uat-archive": "/requests/archive/grouped", "uat-co": "/central/custody"}
    async with app.router.lifespan_context(app):
        for login, path in paths.items():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://127.0.0.1") as client:
                response = await client.post("/login", data={"username": login, "password": passwords[login]})
                require(response.status_code == 303 and "session" in client.cookies, "login " + login)
                require((await client.get(path)).status_code == 200, path)
                result = await client.get("/search/results", params={"query": "" if login == "uat-admin" else "пац тес"})
                count = {"uat-admin": 4, "uat-a": 3, "uat-b": 1}.get(login, 0)
                marker = '>Открыть<' if login == "uat-admin" else 'class="ci"'
                require(result.status_code == 200 and result.text.count(marker) == count, "scope " + login)
                if login == "uat-a":
                    require(all(s in result.text for s in ("2024", "2025", "Филиал A")), "instances")
                    by_number = await client.get("/search/results", params={"query": "UAT-1"})
                    require('class="ci"' not in by_number.text, "general search must use name")
                register = await client.get(f"/boxes/{box}/register")
                require(register.status_code == (200 if login == "uat-a" else 403), "print scope " + login)
                if login != "uat-a":
                    require("Пациент" not in register.text, "register leak")


async def competing_scans(db, actor, location):
    """Two committed runtime sessions race for one physical card."""
    async with db.transaction() as s:
        boxes = [(await PostgreSQLShipmentWorkflow(s).create_box(
            location_id=location, actor_id=actor, service_year=2026)).id for _ in range(2)]
    barrier = asyncio.Barrier(2)

    async def scan(box):
        async with db.transaction() as s:
            await s.execute(text("SELECT 1"))
            await barrier.wait()
            result = await s.scalar(text("""
                SELECT medarchive_register_card_command(:actor,:box,'UAT-RACE','Test Race',
                       DATE '1980-01-01',NULL,'medical_system_qr',false,:key,:key)
            """), dict(actor=actor, box=box, key=uuid4()))
            return result["result_code"]

    codes = await asyncio.wait_for(asyncio.gather(*(scan(b) for b in boxes)), timeout=20)
    require(sorted(codes) == ["membership", "success"], "concurrent registration")
    async with db.transaction() as s:
        require(await s.scalar(text("""
            SELECT count(*)=1 AND count(m.id)=1 FROM cards c
            LEFT JOIN box_card_memberships m ON m.card_id=c.id AND m.removed_at IS NULL
            WHERE c.card_number='UAT-RACE'
        """)), "duplicate or unboxed card")
        empty = await s.scalar(text("""
            SELECT id FROM boxes WHERE service_year=2026 AND NOT EXISTS
                (SELECT FROM box_card_memberships WHERE box_id=boxes.id)
        """))
        await PostgreSQLShipmentWorkflow(s).write_off_box(box_id=empty, actor_id=actor)
    async with db.transaction() as s:
        require(await s.scalar(text("SELECT status FROM boxes WHERE id=:b"), {"b": empty}) == "written_off",
                "empty box writeoff")


async def repack_http(password, box, card):
    # Submit the actual empty option "Новая коробка", not a fabricated target UUID.
    app = create_app()
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        login = await client.post("/login", data={"username": "uat-archive", "password": password})
        require(login.status_code == 303, "archive login")
        result = await client.post("/placement/repack", data={
            "source_box_id": str(box), "target_box_id": "", "card_ids": [str(card)],
            "return_storage": "true", "command_id": str(uuid4()),
        })
        require(result.status_code == 303 and result.headers["location"] == f"/storage?box_id={box}",
                f"repack HTTP {result.status_code}")


async def journey(runtime, archive_password):
    """Same two UUIDs across all five routes, including real deferred commits."""
    db = Database(runtime)
    try:
        async with db.transaction() as s:
            users = dict((await s.execute(text("SELECT username,id FROM users"))).all())
            locations = dict((await s.execute(text("""
                SELECT l.kind,l.id FROM locations l LEFT JOIN branches b ON l.branch_id=b.id
                WHERE l.branch_id IS NULL OR b.code='UAT-A'
            """))).all())
            courier = await s.scalar(text("SELECT id FROM couriers"))
            box = await s.scalar(text("SELECT id FROM boxes WHERE box_number='BX-1'"))
            cards = list(await s.scalars(text("SELECT card_id FROM box_card_memberships WHERE box_id=:b"),
                                         {"b": box}))
            require(len(cards) == 2, "initial composition")
            shelf = await s.scalar(text("SELECT id FROM archive_shelves"))
        branch, archive, office = users["uat-a"], users["uat-archive"], users["uat-co"]
        await competing_scans(db, branch, locations["branch"])
        routes = [
            ("branch", "archive", branch, archive, "branch_archive"),
            ("archive", "branch", archive, branch, "archive_branch"),
            ("branch", "central_office", branch, office, "branch_co"),
            ("central_office", "archive", office, archive, "co_to_archive"),
            ("archive", "central_office", archive, office, "archive_co"),
        ]
        measured = {}
        for source, target, sender, receiver, route in routes:
            async with db.transaction() as s:
                flow = PostgreSQLShipmentWorkflow(s)
                if sender == archive:
                    requests = PostgreSQLGroupedRequests(s)
                    rid = await requests.create_draft(actor_id=receiver, card_ids=cards)
                    await requests.submit(actor_id=receiver, request_id=rid)
                    await requests.start_processing(actor_id=sender, request_id=rid)
                    pending = list(await s.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r AND status='pending'"),
                                                       {"r": rid}))
                    await requests.confirm_found(request_id=rid, actor_id=sender, item_ids=pending)
                    sid = await requests.create_fulfillment_draft(
                        actor_id=sender, request_id=rid, courier_id=courier)
                    require(not await s.scalar(text("SELECT count(*) FROM shipment_boxes WHERE shipment_id=:id"),
                                               {"id": sid}), "unexpected issue box")
                else:
                    if route in ("branch_co", "co_to_archive"):
                        box = (await flow.create_box(location_id=locations[source], actor_id=sender, card_ids=cards)).id
                    sid = (await flow.create_draft(from_location_id=locations[source],
                                                   to_location_id=locations[target], courier_id=courier,
                                                   issued_by=sender)).id
                    await flow.add_box(shipment_id=sid, box_id=box, actor_id=sender)
            async with db.transaction() as s:
                if sender == archive:
                    await PostgreSQLGroupedRequests(s).handover(shipment_id=sid, actor_id=sender)
                else:
                    await PostgreSQLShipmentWorkflow(s).hand_over(shipment_id=sid, actor_id=sender)
            receipt = dict(shipment_id=sid, actor_id=receiver)
            if sender != archive:
                receipt["box_id"] = box

            async def accept(session, actual, key=None):
                service = PostgreSQLShipmentWorkflow(session)
                method = service.receive_issue if sender == archive else service.receive_box
                return await method(**receipt, actual_count=actual, command_id=key)

            key = uuid4()
            for _ in range(2):
                async with db.transaction() as s:
                    result = await accept(s, 1, key)
                    require(not result["accepted"], "mismatch")
                    owners = await current_responsibilities(s, Card, cards)
                    require(all(owners[c].subject_id == courier for c in cards), "courier")
            async with db.transaction() as s:
                result = await accept(s, 2)
                require(result["accepted"], "receipt")
                if route == "branch_co":
                    require(result["auto_unpacked"] and await s.scalar(text("""
                        SELECT status='written_off' AND NOT EXISTS (
                            SELECT FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL)
                        FROM boxes WHERE id=:b
                    """), {"b":box}), "central receipt")
            if route == "archive_branch":
                async with db.transaction() as s:
                    original = await s.scalar(text("""
                        SELECT id FROM domain_events WHERE aggregate_id=:sid AND event_type='shipment.received'
                    """), {"sid": sid})
                    await PostgreSQLShipmentWorkflow(s).correct_issue_receipt(
                        **receipt, original_event_id=original, reason="Ошибочное подтверждение")
                async with db.transaction() as s:
                    require(await s.scalar(text("SELECT status FROM archive_requests WHERE id=:r"),
                                           {"r": rid}) == "processing", "reopening")
                    stats = await movement_series(s, route=route)
                    require([m["total"] for m in stats] == [0, 2, 0] and stats[0]["corrections"] == 1,
                            "cancelled receipt still counted")
                    require((await accept(s, 2))["accepted"], "retry")
            async with db.transaction() as s:
                owners = await current_responsibilities(s, Card, cards)
                require(all(owners[c].subject_id == locations[target] for c in cards), "recipient")
                stats = await movement_series(s, route=route)
                require([m["total"] for m in stats] == [int(sender != archive), 2, 2] and stats[0]["mismatches"] == 1, route)
                measured[route] = dict(totals=[m["total"] for m in stats], mismatches=stats[0]["mismatches"],
                                       corrections=stats[0]["corrections"])
                if sender == archive:
                    require(await s.scalar(text("SELECT status FROM archive_requests WHERE id=:r"),
                                           {"r": rid}) == "completed", "request")
                if receiver == archive:
                    await PostgreSQLArchiveWorkflow(s).place_box(box_id=box, shelf_id=shelf, actor_id=archive)
            if route == "co_to_archive":
                await repack_http(archive_password, box, cards[0])
                async with db.transaction() as s:
                    history = (await s.execute(text("""
                        SELECT box_id,removed_at IS NULL FROM box_card_memberships
                        WHERE card_id=:card ORDER BY added_at
                    """), {"card": cards[0]})).all()
                    require(history[-2] == (box, False) and history[-1][0] != box and history[-1][1],
                            "archive repack history")
        async with db.transaction() as s:
            await PostgreSQLCardCustodyWorkflow(s).mark_external(
                card_id=cards[0], actor_id=office, custody_status="at_court", organization="Суд UAT")
        async with db.transaction() as s:
            card = await PostgreSQLCardCustodyWorkflow(s).return_to_central_office(card_id=cards[0], actor_id=office)
            require(card.custody_status == "available" and card.service_year == 2024, "custody")
        return measured
    finally:
        await db.close()


HISTORY_COMMAND = """
    SELECT medarchive_set_permission_command($1,$2,'history_view',$3,$4,$4)::text
"""


async def competing_grants(runtime, admin):
    """Same command in independent runtime sessions must persist just once."""
    inspector = await asyncpg.connect(admin)
    try:
        actor = await inspector.fetchval("SELECT id FROM users WHERE username='uat-admin'")
        target, version = await inspector.fetchrow("SELECT id,session_version FROM users WHERE username='uat-a'")
        key = uuid4()
        barrier = asyncio.Barrier(2)

        async def grant():
            conn = await asyncpg.connect(runtime)
            try:
                await barrier.wait()
                return await conn.fetchval(HISTORY_COMMAND, actor, target, True, key)
            finally:
                await conn.close()

        first, second = await asyncio.wait_for(asyncio.gather(grant(), grant()), timeout=20)
        require(first == second and json.loads(first)["result_code"] == "success", "history grant race")
        require(await inspector.fetchval("""
            SELECT (SELECT count(*) FROM command_ledger WHERE command_id=$1)=1
               AND (SELECT count(*) FROM user_permissions WHERE user_id=$2 AND permission_code='history_view')=1
               AND (SELECT count(*) FROM admin_security_audit WHERE target_user_id=$2 AND actor_user_id=$3
                    AND event_type='admin.permission_granted' AND payload->>'permission_code'='history_view')=1
               AND (SELECT session_version FROM users WHERE id=$2)=$4
        """, key, target, actor, version), "duplicate grant, audit or unexpected logout")
        return actor, target, key, first
    finally:
        await inspector.close()


async def verify(passwords, docker, admin):
    runtime = os.environ["MEDARCHIVE_DATABASE_URL"].replace("+asyncpg", "")
    admin = admin.replace("+asyncpg", "")
    conn = await asyncpg.connect(runtime)
    try:
        await runtime_boundary(conn)
        box = await conn.fetchval("SELECT id FROM boxes WHERE box_number='BX-1'")
        require(box, "fixture box")
    finally:
        await conn.close()
    await http_checks(passwords, box)
    measured = await journey(os.environ["MEDARCHIVE_DATABASE_URL"], passwords["uat-archive"])
    grants = Path(__file__).resolve().parents[2] / "db/postgresql/grant-backup-read.sql"
    subprocess.run(docker + ["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "medarchive_uat"],
                   text=True, input="SET ROLE medarchive_owner;\n" + grants.read_text(), check=True)
    actor, target, key, original = await competing_grants(runtime, admin)
    source = await snapshot(admin)
    # A second database in the same disposable cluster retains cluster-wide roles.
    dump = subprocess.check_output(docker + ["pg_dump", "-Fc", "-U", "medarchive_backup", "medarchive_uat"])
    subprocess.run(docker + ["createdb", "-U", "postgres", "uat_restore"], check=True)
    subprocess.run(docker + ["pg_restore", "-U", "postgres", "-d", "uat_restore", "--exit-on-error"],
                   input=dump, check=True)
    copy = admin.rsplit("/", 1)[0] + "/uat_restore"
    restored = await snapshot(copy)
    require(source[0] == restored[0], "0075 catalog/ACL mismatch")
    require(source[1] == restored[1], "0075 data mismatch")
    conn = await asyncpg.connect(runtime.rsplit("/", 1)[0] + "/uat_restore")
    try:
        await runtime_boundary(conn)
        require(await conn.fetchval(HISTORY_COMMAND, actor, target, True, key) == original,
                "restored grant lost its original response")
        conflict = await conn.fetchval(HISTORY_COMMAND, actor, target, False, key)
        require(json.loads(conflict)["result_code"] == "idempotency_key_reused", "restored command key reused")
    finally:
        await conn.close()
    require(await snapshot(copy) == source, "replay modified restored data or ACL")
    if directory := os.getenv("RUNNER_TEMP"):
        report = dict(revision=HEAD, routes=measured, restored_relations=len(source[1]),
                      history_grants=1, grant_audit=1, restored_replay=True, catalog_acl_equal=True)
        (Path(directory) / "p07-runtime.json").write_text(json.dumps(report, indent=2))
    print("P07-08: concurrent history_view grant, single ledger/audit and restored replay passed")
    print("P06: runtime login, scope, concurrent scans, five routes, custody, catalog, 0075 restore passed")
