"""I11-C01 on the disposable local_uat cluster. Only the read-only observer sees the ledger."""
import asyncio
import json
from uuid import UUID, uuid4

from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_responsibility import current_responsibilities
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.migrations.p00_catalog import require


async def race_snapshot(observer):
    # Tiny isolated fixture. Compare whole rows, including history, not just active counts.
    tables = ("cards", "boxes", "box_cycles", "box_card_memberships", "box_placements",
              "card_placements", "archive_requests", "archive_request_items", "shipments",
              "shipment_cards", "shipment_boxes", "domain_events", "command_ledger")
    return {table: {row[0] for row in await observer.fetch(f"SELECT to_jsonb(t)::text FROM public.{table} t")}
            for table in tables}


async def race(db, observer, scenario, sql, attempts, rejection, command_type, inserts):
    """Run both commands through commit, including the business refusal."""
    before = await race_snapshot(observer)
    barrier = asyncio.Barrier(2)
    sessions = {}
    require(len(attempts) == 2, "expected two different actors")

    async def execute(actor, params):
        async with db.transaction() as s:
            login, role, pid, xid, restricted = (await s.execute(text("""
                SELECT session_user, current_user, pg_backend_pid(), pg_current_xact_id()::text,
                       NOT rolsuper AND NOT pg_has_role(current_user,'medarchive_owner','SET')
                       AND NOT has_table_privilege('command_ledger','SELECT')
                       AND NOT EXISTS (
                           SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p')
                           AND has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE'))
                FROM pg_roles WHERE rolname=current_user
            """))).one()
            require(login == role == "medarchive_runtime" and restricted, "unexpected runtime privileges")
            sessions[actor] = dict(login=login, pid=pid, xid=xid)
            await barrier.wait()
            peer, = (sessions[a] for a in attempts if a != actor)
            require(pid != peer["pid"] and xid != peer["xid"], "shared connection or transaction")
            key = uuid4()
            result = await s.scalar(text(sql), dict(actor=actor, key=key, **params))
            require(result["command_id"] == str(key), "wrong command response")
            if result["result_code"] == "success":
                # Keep the winner uncommitted until PostgreSQL confirms actual contention.
                while not await s.scalar(text("SELECT pg_backend_pid()=ANY(pg_blocking_pids(:peer))"),
                                         {"peer": peer["pid"]}):
                    await asyncio.sleep(0.01)
                peer["blocked_by"] = pid
            return result

    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        tasks = {a: group.create_task(execute(a, p)) for a, p in attempts.items()}
    codes = {a: task.result()["result_code"] for a, task in tasks.items()}
    require(set(codes.values()) == {rejection, "success"}, f"{scenario}: {list(codes.values())}")
    winner, = (a for a in attempts if codes[a] == "success")
    result = tasks[winner].result()
    after = await race_snapshot(observer)
    changes = {}
    expected = dict(command_ledger=1, domain_events=2, **inserts)
    for table, rows in before.items():
        new = after[table] - rows
        require(rows <= after[table] and len(new) == expected.get(table, 0), f"{scenario}: unexpected {table} changes")
        changes[table] = [json.loads(row) for row in new]

    entry, = changes["command_ledger"]
    require(entry["actor_user_id"] == str(winner) and entry["command_type"] == command_type
            and entry["command_id"] == result["command_id"] and entry["result_envelope"] == result,
            "wrong committed command")
    evidence = [dict(**sessions[a], code=codes[a]) for a in attempts]
    return winner, result["result_payload"], changes, evidence


async def check_history(observer, events, actor, kind, target, types):
    author = await observer.fetchval("""
        SELECT jsonb_build_object('name', u.full_name, 'branch', u.branch_id, 'unit', l.name)
        FROM users u JOIN locations l ON l.kind=u.role AND l.branch_id IS NOT DISTINCT FROM u.branch_id
        WHERE u.id=$1
    """, actor)
    events.sort(key=lambda e: e["id"])
    require([e["event_type"] for e in events] == types and all(
        e["aggregate_type"] == kind and e["aggregate_id"] == target and e["actor_user_id"] == str(actor)
        and e["payload"]["history_actor"] == json.loads(author) for e in events
    ), "inconsistent event history")


async def competing_scans(db, observer, users, location):
    """check_cards_boxes.race with two branch users and the five-field Q15 identity."""
    actor = users["uat-a"]
    async with db.transaction() as s:
        branch = await s.scalar(text("SELECT branch_id FROM users WHERE id=:id"), {"id": actor})
        other = await PostgreSQLAdminService(s).create_user(
            username="uat-peer", full_name="Тест UAT Peer", role="branch", branch_id=branch,
            password_hash="!", actor_id=users["uat-admin"])
        boxes = {a: (await PostgreSQLShipmentWorkflow(s).create_box(
            location_id=location, actor_id=a, service_year=2026)).id for a in (actor, other.id)}
    require(len(set(boxes.values())) == 2, "expected two boxes")
    require(not await observer.fetchval("SELECT EXISTS(SELECT FROM cards WHERE card_number='UAT-RACE')"),
            "registration fixture already exists")
    winner, payload, changes, evidence = await race(db, observer, "C01-01", """
        SELECT public.medarchive_register_card_command(:actor,:box,'UAT-RACE','Test Race',
               DATE '1980-01-01',NULL,'medical_system_qr',false,:key,:key)
    """, {a: dict(box=b) for a, b in boxes.items()}, "membership", "register_card",
        dict(cards=1, box_card_memberships=1))

    card, = changes["cards"]
    member, = changes["box_card_memberships"]
    box = str(boxes[winner])
    require(payload == dict(registration_code="created", card_id=card["id"], box_id=box)
            and card["card_number"] == "UAT-RACE" and card["full_name"] == "Test Race"
            and card["date_of_birth"] == "1980-01-01" and card["service_year"] == 2026
            and card["origin_branch_id"] == str(branch) and card["current_location_id"] == str(location)
            and card["status"] == "active" and card["created_by"] == str(winner), "wrong registration identity")
    require(member["card_id"] == card["id"] and member["box_id"] == box
            and member["box_cycle_id"] is None and member["removed_at"] is None
            and member["added_by"] == str(winner), "wrong membership")
    events = changes["domain_events"]
    await check_history(observer, events, winner, "card", card["id"],
                        ["card.registered_from_medical_system_qr", "card.added_to_box"])
    require(all(e["payload"]["box_id"] == box and e["payload"]["location_id"] == str(location) for e in events)
            and events[0]["payload"]["origin_branch_id"] == str(branch)
            and events[0]["payload"]["service_year"] == 2026, "wrong box or year in history")

    empty, = (b for a, b in boxes.items() if a != winner)
    async with db.transaction() as s:
        await PostgreSQLShipmentWorkflow(s).write_off_box(box_id=empty, actor_id=actor)
    async with db.transaction() as s:
        require(await s.scalar(text("SELECT status FROM boxes WHERE id=:b"), {"b": empty}) == "written_off",
                "empty box writeoff")
    return evidence


async def competing_reservations(db, observer, users, locations, card):
    """check_box_logistics.race after the first real receipt and placement."""
    branch, office = users["uat-a"], users["uat-co"]
    units = {branch: locations["branch"], office: locations["central_office"]}

    async def check_archive():
        async with db.transaction() as s:
            owner = (await current_responsibilities(s, Card, [card]))[card]
            require(owner.subject_kind == "location" and owner.subject_id == locations["archive"]
                    and await s.scalar(text("""
                        SELECT status='active' AND custody_status='available' AND current_shipment_id IS NULL
                        FROM cards WHERE id=:card
                    """), {"card": card}), "archive responsibility or availability changed")

    await check_archive()
    require(not await observer.fetchval("SELECT EXISTS(SELECT FROM archive_request_items WHERE card_id=$1)", card),
            "already requested")
    winner, payload, changes, evidence = await race(db, observer, "C01-02", """
        SELECT public.medarchive_grouped_draft_command(:actor,'create',NULL,ARRAY[CAST(:card AS uuid)],:key,:key)
    """, {a: dict(card=card) for a in units}, "reserved", "grouped_draft.create",
        dict(archive_requests=1, archive_request_items=1))

    request, = changes["archive_requests"]
    item, = changes["archive_request_items"]
    rid = payload["request_id"]
    require(request["id"] == rid and request["status"] == "draft" and request["requested_by"] == str(winner)
            and request["requester_location_id"] == str(units[winner]), "wrong draft")
    require(item["request_id"] == rid and item["status"] == "pending" and item["reservation_active"]
            and item["card_id"] == str(card) and item["added_by"] == str(winner), "wrong reservation")
    await check_history(observer, changes["domain_events"], winner, "archive_request", rid,
                        ["archive_request.created", "archive_request.item_added"])
    await check_archive()
    # Release only after verifying the committed state, so the five-route journey can continue.
    async with db.transaction() as s:
        await PostgreSQLGroupedRequests(s).cancel(actor_id=winner, request_id=UUID(rid))
    return evidence
