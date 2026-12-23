"""CI-only P00 scenario runner for the disposable I01 databases."""
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import asyncpg

from tests.migrations.p00_catalog import catalog, compare_catalog, fingerprints, require

HEAD = "0067_system_units"
SOURCE = "medarchive_i01"
PREFLIGHT = (Path(__file__).resolve().parents[2] / "migrations/sql/0068_preflight.sql").read_text(encoding="utf-8")


@asynccontextmanager
async def connect(phase, runtime=False, *, revision=HEAD):
    url = urlsplit(os.environ["ADMIN_URL"])
    require(os.getenv("GITHUB_ACTIONS") == "true" and phase in ("seed", "verify", "q15")
            and os.environ["EXPECTED_ALEMBIC_HEAD"] == revision
            and revision in (HEAD, "0068_cards_boxes", "0069_box_logistics", "0070_year_guards", "0071_service_year", "0072_history_view", "0073_archive_issue", "0074_request_results", "0075_central_receipt", "0076_local_consistency", "0077_manifest_checks")
            and url.scheme == "postgresql" and url.hostname == "localhost" and url.port == 5432
            and url.username == "postgres" and url.path == "/" + SOURCE
            and not url.query and not url.fragment, "expected disposable I01 service and revision")
    database = SOURCE + {"seed": "", "verify": "_restore", "q15": "_q15"}[phase]
    user = "medarchive_runtime" if runtime else "postgres"
    db = await asyncpg.connect(
        host="127.0.0.1", port=5432, database=database, user=user,
        password=os.environ["P00_RUNTIME_PASSWORD"] if runtime else url.password,
        server_settings={"timezone": "UTC", "search_path": "pg_catalog,public"},
    )
    try:
        require(db.get_server_version().major == 16 and
                tuple(await db.fetchrow("SELECT current_database(),session_user,current_user"))
                == (database, user, user), "unexpected I01 session")
        if not runtime:
            require(await db.fetchval("SELECT array_agg(version_num) FROM public.alembic_version") == [revision]
                    and await db.fetchval("SELECT count(*) FROM public.i01_backup_probe") == 2,
                    "missing I01 revision or probe")
        yield db
    finally:
        await db.close()


async def command(runtime, name, *args):
    # Each call commits independently so deferred checks run on real transitions.
    params = ", ".join(f"${i+1}" for i in range(len(args) + 2))
    sql = f"SELECT public.medarchive_{name}_command({params})"
    envelope = json.loads(await runtime.fetchval(sql, *args, uuid4(), uuid4()))
    require(envelope["result_code"] == "success", "rejected command " + name)
    return envelope["result_payload"]


async def inspect_data(db, years, origins):
    await db.execute("SELECT medarchive_validate_request_reservation(id) FROM archive_requests")
    await db.execute("SELECT medarchive_validate_target_receipts(id) FROM shipments")
    return dict(await db.fetch(PREFLIGHT, json.dumps(years), json.dumps(origins)))


async def shipment_counts(db):
    return [dict(row) for row in await db.fetch("""
        SELECT src.kind AS source, dst.kind AS destination, s.request_id IS NOT NULL AS grouped,
               s.status, s.handed_over_at IS NOT NULL AS handed_over, count(*) AS total
        FROM shipments s JOIN locations src ON src.id=s.from_location_id
        JOIN locations dst ON dst.id=s.to_location_id GROUP BY 1,2,3,4,5 ORDER BY 1,2,3,4,5
    """)]


async def scenarios(db, runtime):
    results = {}

    async def expect(label, years, origins, **expected):
        async with db.transaction(isolation="repeatable_read", readonly=True):
            actual = await inspect_data(db, years, origins)
            shipments = await shipment_counts(db)
        require(actual == expected, f"{label} expected {expected}, found {actual}")
        results[label] = dict(blockers=actual, shipments=shipments)
        print("P00 scenario passed", label)

    await expect("empty", [], [])
    # Only the initial synthetic administrator needs owner bootstrap.
    async with db.transaction():
        await db.execute("SET LOCAL ROLE medarchive_owner")
        admin = await db.fetchval("""
            INSERT INTO users(username,password_hash,full_name,role)
            VALUES ('p00','!','P00','admin') RETURNING id
        """)
    await runtime.execute("SELECT public.medarchive_ensure_system_locations()")

    async def directory(kind):
        result = await command(runtime, "directory", admin, kind, "create", None, "P00", "P00", True)
        return UUID(result["object_id"])

    branch = await directory("branch")
    courier = await directory("courier")
    await directory("section")
    shelf = await directory("shelf")
    source = await db.fetchval("SELECT id FROM locations WHERE branch_id=$1", branch)
    archive = await db.fetchval("SELECT id FROM locations WHERE kind='archive'")

    async def actor(role, unit=None):
        result = await command(runtime, "user_admin", admin, "create", None, role, role, role,
                               unit, "!", True, False)
        return UUID(result["user_id"])

    sender = await actor("branch", branch)
    receiver = await actor("archive")
    office = await actor("central_office")
    cards, years = [], []
    for label, year in (("P00-1", 2024), ("P00-2", 2024), ("P00-3", 2024)):
        result = await command(runtime, "register_card", sender, label, label, date(1980, 1, 1),
                               None, "medical_system_qr", False)
        cards.append(UUID(result["card_id"]))
        years.append(dict(card_id=result["card_id"], service_year=year))
    result = await command(runtime, "pack", sender, source, None, cards, "create", False)
    box = UUID(result["box_id"])
    origin = dict(box_id=str(box), location_id=str(source), branch_id=str(branch), kind="branch",
                  mode="initial", service_year=2024)
    origins = [origin]
    await expect("packed", years, origins)
    await expect("missing_years", [], origins, card_year=3)
    await expect("ambiguous_year", years + [years[0]], origins, card_year=1)
    await expect("missing_origin", years, [], box_origin=1)
    await expect("wrong_origin", years, [dict(origin, location_id=str(archive))], box_origin=1)
    await expect("wrong_box_year", years, [dict(origin, service_year=2023)], initial_box_year=3)
    await expect("mixed_with_year", years, [dict(origin, mode="mixed")], box_origin=1)

    result = await command(runtime, "shipment_draft", sender, "create", None, source, archive, courier, [])
    sid = UUID(result["shipment_id"])
    await command(runtime, "shipment_draft", sender, "add", sid, None, None, None, [box])
    await expect("draft_shipment", years, origins, open_shipment=1)
    await command(runtime, "shipment_transport", sender, "handover", sid, None)
    await expect("in_transit", years, origins, open_shipment=1, transit_pointer=4)
    await command(runtime, "shipment_discrepancy", receiver, "record", sid, box, None, "missing_box", None)
    await expect("missing_box", years, origins, open_shipment=1, transit_pointer=4, open_discrepancy=1)
    issue = await db.fetchval("SELECT id FROM shipment_discrepancies")
    await command(runtime, "shipment_discrepancy", receiver, "resolve", sid, None, issue, None, None)
    await command(runtime, "shipment_transport", receiver, "receive_box", sid, box)
    await expect("received", years, origins)
    event = await db.fetchval("SELECT id FROM domain_events WHERE event_type='shipment.box_received'")
    await command(runtime, "shipment_discrepancy", receiver, "correct", sid, box, None, "wrong_box", event)
    await expect("invalidated", years, origins, open_shipment=1, receipt=1)
    await command(runtime, "shipment_discrepancy", receiver, "reconfirm", sid, box, None, None, None)
    await command(runtime, "storage", receiver, "place", [box], shelf)
    await expect("reconfirmed", years, origins)

    result = await command(runtime, "grouped_draft", office, "create", None, cards[:2])
    rid = UUID(result["request_id"])
    reserved = dict(open_request=1, active_reservation=2)
    await expect("draft_request", years, origins, **reserved)
    await command(runtime, "grouped_draft", office, "submit", rid, [])
    await expect("submitted", years, origins, **reserved)
    await command(runtime, "grouped_process", receiver, "start", rid, None, None, "")
    await expect("extracted", years, origins, **reserved)
    result = await command(runtime, "grouped_fulfill", receiver, "create", rid, None, courier, [])
    sid = UUID(result["shipment_id"])
    await command(runtime, "grouped_fulfill", receiver, "handover", None, sid, None, [])
    items = [r[0] for r in await db.fetch("SELECT request_item_id FROM shipment_cards ORDER BY card_id")]
    await command(runtime, "grouped_fulfill", office, "receive", None, sid, None, items[:1])
    await expect("partial_p09", years, origins, open_shipment=1, unboxed_p09=1, transit_pointer=1, **reserved)
    await command(runtime, "grouped_fulfill", office, "receive", None, sid, None, items[1:])
    await expect("completed_p09", years, origins)
    # The last card closes the first cycle. Its return opens a new one.
    # The original shipment must still have all three historical cargo links.
    draft = await command(runtime, "grouped_draft", office, "create", None, cards[2:])
    await command(runtime, "grouped_cancel", office, UUID(draft["request_id"]), "", "{}")
    await expect("cancelled_request", years, origins)
    result = await command(runtime, "grouped_draft", office, "create", None, cards[2:])
    rid = UUID(result["request_id"])
    await command(runtime, "grouped_draft", office, "submit", rid, [])
    await command(runtime, "grouped_process", receiver, "start", rid, None, None, "")
    await expect("closed_cycle", years, origins, open_request=1, active_reservation=1)
    item = await db.fetchval("SELECT id FROM archive_request_items WHERE request_id=$1", rid)
    await command(runtime, "grouped_process", receiver, "remove", rid, item, box, "P00")
    await expect("returned", years, origins, open_request=1, active_reservation=1)
    await command(runtime, "grouped_process", receiver, "complete_empty", rid, None, None, "")
    await command(runtime, "storage", receiver, "place", [box], shelf)
    await expect("complete_empty", years, origins)
    return dict(years=years, origins=origins, scenarios=results)


async def runtime_boundary(runtime):
    await runtime.execute("SELECT id FROM public.cards LIMIT 1")
    for sql in ("SELECT command_id FROM public.command_ledger LIMIT 0",
                "UPDATE public.cards SET status=status WHERE false", "SET ROLE medarchive_owner"):
        try:
            await runtime.execute(sql)
        except asyncpg.InsufficientPrivilegeError:
            continue
        raise RuntimeError("runtime operation unexpectedly allowed")


async def snapshot(db, evidence):
    async with db.transaction(isolation="repeatable_read", readonly=True):
        cat = await catalog(db)
        require(not await inspect_data(db, evidence["years"], evidence["origins"]), "final blockers")
        data = await fingerprints(db, cat)
        for table, count in dict(cards=3, boxes=1, box_cycles=2, box_card_memberships=4,
                                 box_placements=2, shipments=2, shipment_boxes=1, shipment_cards=2,
                                 shipment_discrepancies=1, box_receipt_invalidations=1,
                                 grouped_fulfillment_courier_snapshot=1, archive_requests=3,
                                 archive_request_items=4).items():
            require(data[table][0] == count, "fixture coverage " + table)
        for table in ("command_ledger", "admin_security_audit", "domain_events"):
            require(data[table][0] > 0, "empty history " + table)
        require(await db.fetchval("""
            SELECT (SELECT count(*) FROM box_card_memberships WHERE removed_at IS NULL)=1
               AND (SELECT count(*) FROM archive_request_items
                    WHERE status='completed' AND source_membership_id IS NOT NULL)=2
               AND (SELECT count(*) FROM shipments WHERE status='received')=2
               AND (SELECT count(*) FROM archive_requests WHERE status='completed')=2
               AND (SELECT count(*) FROM archive_requests WHERE status='cancelled')=1
               AND (SELECT count(*) FROM archive_request_items WHERE returned_membership_id IS NOT NULL)=1
               AND (SELECT count(*) FROM box_cycles WHERE ended_at IS NOT NULL)=1
        """), "missing completed history")
        return cat, data


async def main(phase):
    os.umask(0o077)
    temp = Path(os.environ["RUNNER_TEMP"])
    private = temp / "p00-private.json"
    async with connect(phase) as db, connect(phase, runtime=True) as runtime:
        await runtime_boundary(runtime)
        if phase == "seed":
            initial = await catalog(db)
            for rel in initial["relations"]:
                if rel["kind"] == "r" and rel["name"] not in ("alembic_version", "i01_backup_probe"):
                    name = rel["name"].replace('"', '""')
                    require(not await db.fetchval(f'SELECT EXISTS(SELECT FROM public."{name}")'),
                            "nonempty I01 source")
            evidence = await scenarios(db, runtime)
            cat, data = await snapshot(db, evidence)
            require(cat == initial, "schema changed during fixture creation")
            private.write_text(json.dumps(dict(catalog=cat, data=data, evidence=evidence)))
        else:
            before = json.loads(private.read_text())
            evidence = before["evidence"]
            cat, data = await snapshot(db, evidence)
            compare_catalog(before["catalog"], cat)
            require(before["data"].keys() == data.keys(), "restored relation set differs")
            for name, fingerprint in data.items():
                require(before["data"][name] == fingerprint, "restore content mismatch in " + name)
            require(await shipment_counts(db) == evidence["scenarios"]["complete_empty"]["shipments"],
                    "restored shipment groups differ")
            report = dict(head=HEAD, scenarios=evidence["scenarios"], catalog=before["catalog"],
                          table_counts={r["name"]: data[r["name"]][0] for r in cat["relations"]
                                        if r["kind"] in ("r", "p")},
                          restored_functions=cat["functions"], recovery="passed")
            (temp / "p00-report.json").write_text(json.dumps(report, indent=2))
            (temp / "0068-evidence.json").write_text(json.dumps({
                "years": evidence["years"], "origins": evidence["origins"],
            }))
            private.unlink()
    print("P00 passed", phase)


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv[1]))
    except asyncpg.PostgresError as error:
        # Never print statement arguments, row detail or server context.
        raise SystemExit(f"P00 {type(error).__name__} SQLSTATE {error.sqlstate}") from None
