"""I01 only. Compare the populated head with the recovered, immutable 0067 source."""
import asyncio
import json
import os
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from tests.migrations.check_p00 import command, connect, runtime_boundary
from tests.migrations.p00_catalog import COMMANDS, MARKERS, catalog, require

HEAD = "0068_cards_boxes"
CURRENT_COMMANDS = COMMANDS - {
    "medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid)",
    "medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)",
} | {
    "medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid,integer)",
    "medarchive_register_card_command(uuid,uuid,text,text,date,text,text,boolean,uuid,uuid)",
    "medarchive_box_year_command(uuid,uuid,integer,text,uuid,uuid)",
}
PATCHES = dict(MARKERS)
PATCHES["pack(uuid,uuid,uuid,uuid[],text,boolean,integer,uuid)"] = (
    PATCHES.pop("pack(uuid,uuid,uuid,uuid[],text,boolean)") + ["service_year", "bm.box_id"]
)


async def compare(before, after, evidence):
    await catalog(before)
    cat = await catalog(after, commands=CURRENT_COMMANDS, patches=PATCHES)
    require({"uq_card_identity", "ck_box_mode", "ck_card_year"} <=
            {r["name"] for r in cat["constraints"]}, "missing 0068 constraints")
    require({"trg_card_identity", "trg_box_identity", "trg_frozen_cycles"} <=
            {r["name"] for r in cat["triggers"]}, "missing identity guards")
    require(not await after.fetchval("""
        SELECT EXISTS(SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace
            AND (proname='medarchive_register_card' OR (proname='medarchive_register_card_command'
            AND pronargs<>10) OR prosrc LIKE '%public.box_cycles%'))
    """), "obsolete intake or cycle routine")
    for row in cat["relations"]:
        if row["kind"] not in ("r", "S") or row["name"] == "alembic_version":
            continue
        name = row["name"].replace('"', '""')
        # Compare the entire original projection as a multiset. No data leaves this process.
        cols = await before.fetchval("""
            SELECT string_agg(quote_ident(attname),',' ORDER BY attnum) FROM pg_attribute
            WHERE attrelid=to_regclass($1) AND attnum>0 AND NOT attisdropped
        """, "public." + name) if row["kind"] == "r" else "last_value,is_called"
        sql = f'SELECT to_jsonb(t)::text AS line FROM (SELECT {cols} FROM public."{name}") t ORDER BY 1'
        require(await before.fetch(sql) == await after.fetch(sql), "0067 data changed in " + name)
    require(await after.fetchval("""
        SELECT NOT EXISTS (SELECT FROM box_card_memberships m LEFT JOIN box_cycles cy ON cy.id=m.box_cycle_id
                           WHERE m.box_id IS DISTINCT FROM cy.box_id)
    """), "lost membership link")
    for card in evidence["years"]:
        require(await after.fetchval("SELECT service_year FROM cards WHERE id=$1", UUID(card["card_id"]))
                == card["service_year"], "wrong migrated year")
    for box in evidence["origins"]:
        row = await after.fetchrow("""
            SELECT origin_location_id::text,origin_branch_id::text,packing_mode,service_year FROM boxes WHERE id=$1
        """, UUID(box["box_id"]))
        require(tuple(row) == tuple(box[k] for k in ("location_id", "branch_id", "mode", "service_year")),
                "wrong migrated origin")


async def repack_migrated(db, runtime):
    """Close the old active membership without mutating its historical cycle."""
    old = await db.fetchrow("""
        SELECT m.id,m.box_id,m.card_id,m.box_cycle_id,c.origin_branch_id,c.service_year
        FROM box_card_memberships m JOIN cards c ON c.id=m.card_id
        WHERE m.removed_at IS NULL AND m.box_cycle_id IS NOT NULL
    """)
    require(old is not None, "missing historical membership")
    cycles = "SELECT * FROM box_cycles ORDER BY id"
    before = await db.fetch(cycles)
    actor = await db.fetchval("SELECT id FROM users WHERE role='archive'")
    await command(runtime, "repack", actor, old["box_id"], None, [old["card_id"]])
    require(await db.fetch(cycles) == before, "repack changed historical cycles")
    require(await db.fetchval("""
        SELECT EXISTS(SELECT FROM box_card_memberships m
            JOIN box_card_memberships n ON n.card_id=m.card_id JOIN cards c ON c.id=m.card_id
            JOIN boxes b ON b.id=n.box_id
            WHERE m.id=$1 AND m.box_cycle_id=$2 AND m.box_id=$3 AND m.removed_at IS NOT NULL
              AND m.removed_by=$4 AND n.box_cycle_id IS NULL AND n.box_id<>m.box_id AND n.removed_at IS NULL
              AND b.packing_mode='mixed' AND b.service_year IS NULL AND c.origin_branch_id=$5 AND c.service_year=$6)
    """, old["id"], old["box_cycle_id"], old["box_id"], actor, old["origin_branch_id"], old["service_year"]),
            "historical repack lost identity or membership")


async def race(db, first, second):
    sender = await db.fetchval("SELECT id FROM users WHERE role='branch'")
    admin = await db.fetchval("SELECT id FROM users WHERE role='admin'")
    branch = await db.fetchrow("SELECT id,branch_id FROM locations WHERE kind='branch'")
    actor = await command(first, "user_admin", admin, "create", None, "p01", "P01", "branch",
                          branch["branch_id"], "!", True, False)

    async def create(actor_id):
        raw = await first.fetchval("""
            SELECT medarchive_pack_command($1,$2,NULL,ARRAY[]::uuid[],'create',false,$3,$3,2025)
        """, actor_id, branch["id"], uuid4())
        return UUID(json.loads(raw)["result_payload"]["box_id"])

    other = UUID(actor["user_id"])
    boxes = [await create(sender), await create(other)]

    async def scan(conn, user, box):
        key = uuid4()
        raw = await conn.fetchval("""
            SELECT medarchive_register_card_command($1,$2,'P01-race','P01',$3,NULL,
                                                   'medical_system_qr',false,$4,$4)
        """, user, box, date(1980, 1, 1), key)
        return json.loads(raw)["result_code"]

    codes = await asyncio.wait_for(asyncio.gather(scan(first, sender, boxes[0]),
                                                 scan(second, other, boxes[1])), timeout=15)
    require(sorted(codes) == ["membership", "success"], "concurrent intake outcome")
    require(await db.fetchval("""
        SELECT (SELECT count(*) FROM cards WHERE card_number='P01-race')=1 AND
            (SELECT count(*) FROM box_card_memberships WHERE box_id=ANY($1) AND box_cycle_id IS NULL)=1
            AND NOT EXISTS (SELECT FROM box_cycles WHERE box_id=ANY($1))
    """, boxes), "duplicate or unboxed card")


async def main():
    path = Path(os.environ["MEDARCHIVE_0068_EVIDENCE_FILE"])
    async with connect("verify") as before:
        os.environ["EXPECTED_ALEMBIC_HEAD"] = HEAD
        async with connect("seed", revision=HEAD) as after:
            await compare(before, after, json.loads(path.read_text()))
            async with (connect("seed", True, revision=HEAD) as first,
                        connect("seed", True, revision=HEAD) as second):
                await runtime_boundary(first)
                await repack_migrated(after, first)
                await race(after, first, second)
    path.unlink()
    print("0068 populated upgrade, protected ACL and two-session intake passed")


if __name__ == "__main__":
    asyncio.run(main())
