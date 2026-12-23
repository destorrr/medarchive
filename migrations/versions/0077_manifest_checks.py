"""I11-E03B-FIX-02. Coalesce pending row checks within each named constraint."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0077_manifest_checks"
down_revision = "0076_local_consistency"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"

# Installed 0076 definitions, including argument types, attributes and search paths.
EXPECTED = {
    "guard_receipt_invalidation()": "f888ae1b5425f9bf43ba0cd1fcadbf2af4ee9e9dc8240ce3900b04cb0907a9b5",
    "guard_request_item_history()": "35c6ff00cca4bfed3117246007bd9cf95b610efc340d3960e2407ad09a661076",
    "guard_target_request_composition()": "f666d9739bb196ce07d0f7d155bfb25e6c6b4b0cece3f15aeb4cba7de824b2b6",
    "rehearsal_manifest_mutation()": "df0f58bcff2d55f5b95adf6bd23c148130241080510c82f92855ae894390c623",
    "check_p09_manifest_deferred()": "c2e248622fb1acdd55c84bed25f53617eba90c60ead3bd6669519d06f84cb922",
    "check_target_request_deferred()": "fda69cec1a70b93a2ad14f4fbe74474ce114a7eddff0ff3c48f5f7df79eda8d7",
    "rehearsal_effective_box_receipt(uuid,uuid)": "d9244d56f6eb4bc4eb3c727c9f241b9a75c26df5fa73dedea894478da4227b06",
    "rehearsal_parent_fulfillment()": "97ae5dbcf1cd6d89cf67ade86da30e32dbb5e7c7bd9b3ac1526cb05f3893eaee",
    "rehearsal_validate_ordinary()": "9d04a8537b579d3c3cfc9c1381e636c095b05570ef3f26ca13db109473c962f5",
    "validate_cargo(uuid)": "6ee34567756b4b08835a2588ca4a0bf5c03dc6faaf47c507db09ce83ab2da85d",
    "validate_issue(uuid)": "cc0a41936df453ee0e01f64e3d763df45b8f3d1238bfeedb107762afc12347fa",
    "validate_request_reservation(uuid)": "19413ace91e0c71b954d117111ff5c1339b7497472971dc33cf5cf812609e698",
    "validate_target_manifest(uuid)": "784a8d4513dfb63e4f21f5ca72e97cfe0cc7922bc4fc2e52e39376adf7a860a9",
    "validate_target_receipts(uuid)": "23654b77a3e203d69ddc92fdf28f7618d8a12ed5d4166cfc0ab2615afd8618ac",
}
# Trigger arguments come from this closed list, never from mutable catalog data.
ORDINARY = "rehearsal_validate_ordinary"
P09 = "check_p09_manifest_deferred"
PARENT = "rehearsal_parent_fulfillment"
RESERVATION = "check_target_request_deferred"
SOURCES = {
    "cards": ("UPDATE", {"trg_cards_rehearsal_manifest": ORDINARY}),
    "shipment_cards": (
        "INSERT OR DELETE OR UPDATE",
        {
            "trg_shipment_cards_rehearsal_manifest": ORDINARY,
            "trg_p09_manifest_consistency": P09,
        },
    ),
    "archive_request_items": (
        "INSERT OR UPDATE",
        {
            "trg_p09_manifest_consistency": P09,
            "trg_rehearsal_parent_fulfillment": PARENT,
            "trg_target_request_consistency": RESERVATION,
        },
    ),
}


def upgrade():
    db = op.get_bind()
    run = db.exec_driver_sql
    run("""LOCK TABLE public.archive_requests, public.archive_request_items, public.shipments,
        public.shipment_boxes, public.shipment_cards, public.cards, public.boxes,
        public.box_card_memberships, public.box_cycles, public.domain_events,
        public.box_receipt_invalidations, public.shipment_discrepancies IN ACCESS EXCLUSIVE MODE""")
    definitions = {}
    for signature, expected in EXPECTED.items():
        name = "public.medarchive_" + signature
        definition = db.execute(
            text("""
            SELECT pg_get_functiondef(oid) FROM pg_proc p
            WHERE oid=to_regprocedure(:name) AND proowner=current_user::regrole
              AND current_setting('transaction_isolation')='read committed'
              AND encode(sha256(convert_to(pg_get_functiondef(oid),'UTF8')),'hex')=:digest
              AND NOT EXISTS (SELECT FROM aclexplode(coalesce(proacl,acldefault('f',proowner)))
                              WHERE grantee<>proowner)
        """),
            {"name": name, "digest": expected},
        ).scalar_one_or_none()
        if not definition:
            raise RuntimeError("0077 unexpected definition, owner, ACL or isolation for " + name)
        definitions[signature.split("(")[0]] = definition
    for table, (events, triggers) in SOURCES.items():
        for trigger, function in triggers.items():
            db.execute(
                text("""
                SELECT oid FROM pg_trigger WHERE tgrelid=to_regclass(:relation) AND tgname=:name
                  AND tgenabled='O' AND tgconstraint<>0 AND tgdeferrable AND tginitdeferred
                  AND tgqual IS NULL AND tgattr=''::int2vector AND tgnargs=0
                  AND tgfoid=to_regprocedure(:function) AND tgtype=:events
            """),
                {
                    "relation": "public." + table,
                    "name": trigger,
                    "function": "public.medarchive_" + function + "()",
                    "events": 17 + 4 * ("INSERT" in events) + 8 * ("DELETE" in events),
                },
            ).scalar_one()
    if run("SELECT EXISTS (" + (SQL / "0076_box_card_violations.sql").read_text() + ")").scalar_one():
        raise RuntimeError("0077 inconsistent active memberships")
    run((SQL / "0077_preflight.sql").read_text())
    run((SQL / "0077_cargo.sql").read_text())
    for sql in (SQL / "0077_pending.sql").read_text().split("-- next"):
        run(sql.strip())
    if run("SELECT to_regrole('medarchive_runtime') IS NOT NULL").scalar_one():
        run("REVOKE ALL ON public.manifest_pending FROM medarchive_runtime")
        run("REVOKE ALL ON FUNCTION public.medarchive_mark_manifest() FROM medarchive_runtime")

    for table, (events, triggers) in SOURCES.items():
        args = ", ".join(f"'{name}'" for name in triggers)
        # PostgreSQL invokes immediate row triggers in name order. Mark before
        # any consumer, even when only one named constraint is immediate.
        run(f"""CREATE TRIGGER trg_00_mark_manifest AFTER {events} ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION public.medarchive_mark_manifest({args})""")

    for function in (ORDINARY, P09, PARENT, RESERVATION):
        body = definitions[function]
        if function == P09:
            # The unconditional validate_target_receipts immediately below
            # delegates to exactly the same manifest validator on 0076.
            body = body.replace("PERFORM public.medarchive_validate_target_manifest(shipment_key);", "")
        guards = []
        for table, (_, triggers) in SOURCES.items():
            if function not in triggers.values():
                continue
            key = {
                "cards": "coalesce(NEW.current_shipment_id,OLD.current_shipment_id)",
                "shipment_cards": "CASE WHEN TG_OP='DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END",
                "archive_request_items": "NEW.request_id",
            }[table]
            guards.append(f"""
    IF TG_TABLE_NAME='{table}' THEN
        DELETE FROM public.manifest_pending WHERE writer=pg_current_xact_id()
          AND source_table=TG_TABLE_NAME AND constraint_name=TG_NAME AND object_id={key};
        IF NOT FOUND THEN RETURN NULL; END IF;
    END IF;""")
        run(body.replace("BEGIN", "BEGIN" + "".join(guards), 1))


def downgrade():
    raise RuntimeError("Restore the verified pre-0077 backup with its matching application.")
