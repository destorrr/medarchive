"""I01 only: real 0068 blocker, lossless upgrade and two-principal reservation."""
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

from tests.migrations.check_cards_boxes import CURRENT_COMMANDS, PATCHES, HEAD as BASE
from tests.migrations.check_p00 import command, connect, runtime_boundary
from tests.migrations.p00_catalog import catalog, require

HEAD = "0069_box_logistics"
COMMANDS = CURRENT_COMMANDS - {
    "medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid[],uuid,uuid)"
} | {
    "medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,jsonb,uuid,uuid)",
    "medarchive_receive_box_command(uuid,uuid,uuid,integer,boolean,uuid,uuid)",
}
MARKERS = {
    **PATCHES,
    "shipment_transport(uuid,text,uuid,uuid)": ["medarchive_dispatch", "handover"],
    "receive_box_command(uuid,uuid,uuid,integer,boolean,uuid,uuid)": [
        "medarchive_rehearsal_effective_box_receipt", "d.kind='missing_box'", "shipment.box_counted",
        "expected=p_actual AND NOT p_mismatch", "archive_request.item_received"],
    "dispatch(uuid,uuid)": ["shipment_boxes", "shipment_cards", "medarchive_validate_cargo"],
    "grouped_fulfill(uuid,text,uuid,uuid,uuid,jsonb)": ["jsonb_object_keys", "requester_location_id"],
}


async def snapshot(db, upgraded):
    cat = await catalog(db, commands=COMMANDS if upgraded else CURRENT_COMMANDS,
                        patches=MARKERS if upgraded else PATCHES)
    result = {}
    async with db.transaction(isolation="repeatable_read", readonly=True):
        for row in cat["relations"]:
            name = row["name"]
            if row["kind"] not in ("r", "p", "S") or name == "alembic_version":
                continue
            fields = "last_value,is_called" if row["kind"] == "S" else "*"
            projection = "to_jsonb(t)"
            if upgraded and name in ("shipments", "archive_requests"):
                column = "boxed" if name == "shipments" else "requester_location_id"
                projection += f" - '{column}'"
            quoted = name.replace('"', '""')
            sql = f'''SELECT ({projection})::text COLLATE "C" FROM
                      (SELECT {fields} FROM public."{quoted}") t ORDER BY 1'''
            digest = hashlib.sha256()
            async for record in db.cursor(sql):
                digest.update(record[0].encode() + b"\n")
            result[name] = digest.hexdigest()
    return result


async def race(db, first, second):
    card, branch, central = await db.fetchrow("""
        SELECT c.id,b.id,o.id FROM cards c JOIN locations l ON l.id=c.current_location_id
        JOIN users b ON b.role='branch' AND b.branch_id=c.origin_branch_id AND b.is_active
        JOIN users o ON o.role='central_office' AND o.is_active
        WHERE l.kind='archive' AND c.status='active' ORDER BY c.id,b.id LIMIT 1
    """)

    async def reserve(conn, actor):
        raw = await conn.fetchval("""
            SELECT medarchive_grouped_draft_command($1,'create',NULL,ARRAY[$2::uuid],$3,$3)
        """, actor, card, uuid4())
        return json.loads(raw)["result_code"]

    codes = await asyncio.wait_for(asyncio.gather(reserve(first, branch), reserve(second, central)), 15)
    require(sorted(codes) == ["reserved", "success"], "unexpected reservation outcomes")
    require(await db.fetchval("""
        SELECT count(*) FROM archive_request_items WHERE card_id=$1 AND reservation_active
    """, card) == 1, "wrong reservation count")


async def exercise(db, runtime, phase, path):
    if phase == "block":
        actor = await db.fetchval("SELECT id FROM users WHERE role='central_office' AND is_active")
        await command(runtime, "grouped_draft", actor, "create", None, [])
    elif phase == "before":
        actor, rid = await db.fetchrow("SELECT requested_by,id FROM archive_requests WHERE status='draft'")
        await command(runtime, "grouped_cancel", actor, rid, "", "{}")
        path.write_text(json.dumps(await snapshot(db, False)))
    else:
        require(json.loads(path.read_text()) == await snapshot(db, True), "0068 projection changed")
        require(await db.fetchval("""
            SELECT NOT EXISTS (SELECT FROM shipments WHERE boxed)
              AND NOT EXISTS (SELECT FROM archive_requests WHERE requester_location_id IS NOT NULL)
              AND EXISTS (SELECT FROM shipment_cards WHERE box_id IS NULL AND request_item_id IS NOT NULL)
              AND to_regprocedure('medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid[],uuid,uuid)') IS NULL
        """), "legacy records or old command changed unexpectedly")
        await runtime_boundary(runtime)


async def main(phase):
    require(phase in ("block", "before", "after"), "unknown phase")
    revision = HEAD if phase == "after" else BASE
    async with (connect("seed", revision=revision) as db,
                connect("seed", True, revision=revision) as first):
        path = Path(os.environ["RUNNER_TEMP"]) / "0068-hashes.json"
        await exercise(db, first, phase, path)
        if phase == "after":
            async with connect("seed", True, revision=revision) as second:
                await race(db, first, second)
            path.unlink()
    print("P03/P04 migration checks passed", phase)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
