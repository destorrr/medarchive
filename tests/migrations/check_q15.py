"""I01 only. Compare the restored, populated 0069 copy and rehearse a dirty cutover."""
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from scripts.q15_preflight import report
from tests.migrations.check_box_logistics import COMMANDS as BOX_COMMANDS, HEAD as BASE, MARKERS as PREVIOUS
from tests.migrations.check_p00 import command, connect, runtime_boundary
from tests.migrations.consistency import verify_consistency
from tests.migrations.p00_catalog import catalog, fingerprints, require

GUARDS = "0070_year_guards"
HEAD = "0077_manifest_checks"
# Last revision before FIX-02 manifest checks. The populated historical fixture
# remains valid through this revision; 0077 preflight is exercised on correctly
# populated 0076 databases by the current-schema suites.
HISTORICAL = "0076_local_consistency"
COMMANDS = BOX_COMMANDS - {
    "medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,jsonb,uuid,uuid)"
} | {
    "medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid,uuid)",
    "medarchive_grouped_found_command(uuid,uuid,uuid[],uuid,uuid)",
    "medarchive_issue_receipt_command(uuid,uuid,integer,boolean,bigint,text,uuid,uuid)",
}
MARKERS = dict(PREVIOUS)
for name in ("pack(uuid,uuid,uuid,uuid[],text,boolean,integer,uuid)",
             "register_card_command(uuid,uuid,text,text,date,text,text,boolean,uuid,uuid)",
             "box_year_command(uuid,uuid,integer,text,uuid,uuid)"):
    MARKERS[name] = PREVIOUS.get(name, []) + ["1900 AND public.medarchive_year_limit()"]


YEAR_MARKERS = dict(MARKERS)
del MARKERS["grouped_fulfill(uuid,text,uuid,uuid,uuid,jsonb)"]
MARKERS["receive_box_command(uuid,uuid,uuid,integer,boolean,uuid,uuid)"] = [
    *PREVIOUS["receive_box_command(uuid,uuid,uuid,integer,boolean,uuid,uuid)"],
    "card.removed_from_box", "box.auto_written_off", "Incomplete extraction",
]
MARKERS["shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)"] = [
    *PREVIOUS["shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)"],
    "box.auto_writeoff_reversed", "ev.id>retirement", "card.added_to_box",
]
MARKERS.update({
    "grouped_found_command(uuid,uuid,uuid[],uuid,uuid)": ["pg_advisory_xact_lock", "grouped_process.found", "reservation_active"],
    "grouped_fulfill(uuid,text,uuid,uuid,uuid)": ["medarchive_validate_issue", "requester_location_id", "standalone_cards"],
    "issue_receipt_command(uuid,uuid,integer,boolean,bigint,text,uuid,uuid)": [
        "shipment.cards_counted", "expected=p_actual AND NOT p_mismatch", "correction_of_event_id", "subsequent"],
    "validate_issue(uuid)": ["sc.box_id IS NOT NULL", "issued_pending_receipt", "medarchive_issue_reopened"],
})


async def snapshot(db, revision):
    at_historical = revision == HISTORICAL
    at_head = revision == HEAD
    patches = PREVIOUS if revision == BASE else MARKERS if at_historical or at_head else YEAR_MARKERS
    cat = await catalog(db, commands=COMMANDS if at_historical or at_head else BOX_COMMANDS, patches=patches)
    async with db.transaction(isolation="repeatable_read", readonly=True):
        if at_historical or at_head:
            await verify_consistency(db)
            require(await db.fetchval("""
                SELECT (SELECT count(*) FROM box_cycles)=2 AND EXISTS (
                    SELECT FROM box_card_memberships m JOIN box_cycles c ON c.id=m.box_cycle_id
                    WHERE m.box_id=c.box_id AND m.removed_at IS NOT NULL)
            """), "missing legacy cycles or membership history")
        data = await fingerprints(db, cat)
    del data["alembic_version"]
    if at_head:
        require(data.pop("manifest_pending") == [0, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"],
                "committed manifest work")
    return data


async def create(conn, actor, loc, year, key):
    return json.loads(await conn.fetchval("""
        SELECT medarchive_pack_command($1,$2,NULL,'{}','create',false,$3,$3,$4)
    """, actor, loc, key, year))


async def scan(conn, actor, box, key):
    return json.loads(await conn.fetchval("""
        SELECT medarchive_register_card_command($1,$2,'Q15','Synthetic Q15','1980-01-01',NULL,
                                                'medical_system_qr',false,$3,$3)
    """, actor, box, key))


async def change(conn, actor, box, key, year, reason=None):
    return json.loads(await conn.fetchval("""
        SELECT medarchive_box_year_command($1,$2,$3,$4,$5,$5)
    """, actor, box, year, reason, key))


async def race(db, first, second, actors, location):
    # Two distinct cards may share all but year. Only one can take the same new identity.
    boxes = []
    for year, actor in zip((1900, 1901), actors, strict=True):
        result = await create(first, actor, location, year, uuid4())
        box = UUID(result["result_payload"]["box_id"])
        boxes.append(box)
        require((await scan(first, actor, box, uuid4()))["result_code"] == "success", "Q15 setup")
    keys = [uuid4(), uuid4()]
    results = await asyncio.wait_for(asyncio.gather(*(
        change(conn, actor, box, key, 1902, "Q15")
        for conn, actor, box, key in zip((first, second), actors, boxes, keys, strict=True)
    )), timeout=15)
    require(sorted(r["result_code"] for r in results) == ["conflict", "success"], "year race outcomes")
    require(await db.fetchval("""
        SELECT (SELECT count(*) FROM command_ledger WHERE command_id=ANY($1::uuid[]))=1
           AND (SELECT count(*) FROM domain_events WHERE payload->>'command_id'=ANY($2::text[]))=2
           AND (SELECT count(*) FROM cards WHERE card_number='Q15')=2
           AND (SELECT count(*) FROM cards WHERE card_number='Q15' AND service_year=1902)=1
    """, keys, list(map(str, keys))), "partial update or duplicate audit")
    require(not (await report(db))["blockers"], "inconsistent composition after race")


async def run(phase):
    revision = {"before": BASE, "seed": BASE, "blocked": BASE, "guarded": GUARDS, "populated": "0071_service_year",
                "history": "0072_history_view", "after": HISTORICAL}[phase]
    target = "seed" if phase in ("before", "populated", "history", "after") else "q15"
    temp = Path(os.environ["RUNNER_TEMP"])
    path = temp / "q15-before.json"
    dirty = temp / "q15-dirty.json"
    evidence = json.loads((temp / "q15-evidence.json").read_text())
    async with (connect(target, revision=revision) as db, connect(target, True, revision=revision) as first):
        await runtime_boundary(first)
        data = await snapshot(db, revision)
        result = await report(db, evidence)
        require(result["readonly"] == "on" and not any(result["evidence"].values()), "Q15 evidence mismatch")
        actors = await db.fetch("SELECT id,branch_id FROM users WHERE role='branch' AND is_active ORDER BY id")
        require(len(actors) == 2 and actors[0][1] == actors[1][1], "expected two branch users")
        actor, other = (r["id"] for r in actors)
        loc = await db.fetchval("SELECT id FROM locations WHERE branch_id=$1", actors[0]["branch_id"])
        if phase in ("before", "seed", "populated", "history", "after"):
            require(not result["blockers"] and result["review"]["reservations"] > 0, "unexpected preflight")
            if phase == "before":
                path.write_text(json.dumps(data))
                return
            require(data == json.loads(path.read_text()), "Q15 changed populated data or restore")
            if phase == "populated":
                return
            if phase in ("history", "after"):
                require(not await db.fetchval("SELECT EXISTS (SELECT FROM user_permissions WHERE permission_code='history_view')"), "automatic history grant")
                require(await db.fetchval("SELECT count(*) FROM pg_trigger WHERE tgname='history_actor' AND tgenabled='O'")==1, "history attribution trigger")
            if phase == "history":
                return
            admin = await db.fetchval("SELECT id FROM users WHERE role='admin'")
            for user in (actor, other):
                await command(first, "set_permission", admin, user, "card_correct", True)
            if phase == "after":
                async with connect(target, True, revision=revision) as second:
                    await race(db, first, second, [actor, other], loc)
                return
            keys = [uuid4() for _ in range(3)]
            created = await create(first, actor, loc, result["year"] + 1, keys[0])
            box = UUID(created["result_payload"]["box_id"])
            changed = await change(first, actor, box, keys[1], 2, "Q15")
            scanned = await scan(first, actor, box, keys[2])
            require(changed["result_code"] == scanned["result_code"] == "success", "missing 0069 defect")
            dirty.write_text(json.dumps(dict(data=await snapshot(db, BASE), keys=list(map(str, keys)), year=result["year"] + 1,
                                             results=[created, changed, scanned])))
            return
        saved = json.loads(dirty.read_text())
        require(data == saved["data"], "Q15 rewrote history")
        require({r["issue"] for r in result["blockers"]} == {"box_year", "card_year"}
                and result["historical_years"], "Q15 did not detect legacy data")
        if phase == "blocked":
            require(await db.fetchval("SELECT to_regprocedure('medarchive_year_limit(timestamptz)') IS NULL"),
                    "partial DDL")
            return
        created, changed, scanned = saved["results"]
        box = UUID(created["result_payload"]["box_id"])
        card = UUID(scanned["result_payload"]["card_id"])
        a, b, c = map(UUID, saved["keys"])
        require(await create(first, actor, loc, saved["year"], a) == created
                and await change(first, actor, box, b, 2, "Q15") == changed
                and await scan(first, actor, box, c) == scanned, "pre-Q15 replay changed")
        require((await scan(first, actor, box, uuid4()))["result_code"] == "year", "inherited invalid year")
        require((await change(first, actor, box, uuid4(), 1899, "Q15"))["result_code"] == "invalid",
                "new invalid batch")
        require(await snapshot(db, GUARDS) == data, "replay or rejection changed data")
        await command(first, "correct_card", actor, card, "Synthetic Q15 B", date(1980, 1, 1), "Q15")
        require(await db.fetchval("SELECT service_year FROM cards WHERE id=$1", card) == 2, "silent correction")
        require((await change(first, actor, box, uuid4(), 1900, "Synthetic evidence"))["result_code"] == "success",
                "protected correction failed")
        final = await report(db)
        require(not final["blockers"] and final["historical_years"], "unresolved rows or lost audit")


if __name__ == "__main__":
    asyncio.run(run(sys.argv[1]))
    print("Q15 passed", sys.argv[1])
