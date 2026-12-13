"""UAT P01/P02. Upgrade only with complete, independently verified evidence."""
import json
import os
import re
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0068_cards_boxes"
down_revision = "0067_system_units"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"


def _evidence(db):
    # No concurrent writers during validation, backfill, and contract switch.
    tables = db.scalars(text("SELECT quote_ident(tablename) FROM pg_tables "
                             "WHERE schemaname='public' ORDER BY tablename")).all()
    db.exec_driver_sql("LOCK TABLE " + ", ".join("public." + name for name in tables)
                       + " IN ACCESS EXCLUSIVE MODE")
    path = os.getenv("MEDARCHIVE_0068_EVIDENCE_FILE")
    evidence = json.loads(Path(path).read_text(encoding="utf-8")) if path else {"years": [], "origins": []}
    params = {k: json.dumps(evidence[k]) for k in ("years", "origins")}
    for name in ("years", "origins"):
        for row in evidence[name]:
            value = row.get("service_year")
            if value is not None and (type(value) is not int or not 1 <= value <= 9999):
                raise RuntimeError("Invalid 0068 year evidence")
    db.exec_driver_sql("SELECT public.medarchive_validate_request_reservation(id) FROM public.archive_requests")
    db.exec_driver_sql("SELECT public.medarchive_validate_target_receipts(id) FROM public.shipments")
    query = (SQL / "0068_preflight.sql").read_text()
    issues = db.execute(text(query.replace("$1::jsonb", "CAST(:years AS jsonb)")
                                 .replace("$2::jsonb", "CAST(:origins AS jsonb)")), params).all()
    if issues:
        raise RuntimeError(f"0068 preflight blocked: {issues}")
    return params


def _links(name, definition):
    """Retarget the installed 0067 guards, keeping unrelated route and receipt patches."""
    s = definition
    if name == "guard_box_membership_mutation":
        s = s.replace("cycle_id uuid;", "").replace(
            "cycle_id := NEW.box_cycle_id;\n        SELECT box_id INTO box_id_value FROM box_cycles WHERE id = cycle_id;",
            """IF TG_OP='INSERT' AND NEW.box_cycle_id IS NOT NULL THEN
            RAISE EXCEPTION 'Cycles are historical' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND (NEW.box_id<>OLD.box_id OR NEW.id<>OLD.id) THEN
            RAISE EXCEPTION 'Immutable membership' USING ERRCODE='23514';
        END IF;
        box_id_value := NEW.box_id;""")
    if name == "box_writeoff":
        s = s.replace("cy public.box_cycles%ROWTYPE;", "")
        s = re.sub(r"SELECT \* INTO cy FROM public.box_cycles.*?END IF;", "", s, flags=re.S)
        s = s.replace("'cycle_id',cy.id,'cycle_number',cy.cycle_number,", "")
        s = s.replace("JOIN public.box_cycles c ON c.id=m.box_cycle_id WHERE c.box_id", "WHERE m.box_id")
    if name == "shipment_transport":
        s = s.replace("PERFORM 1 FROM public.box_cycles WHERE box_id=bid AND ended_at IS NULL FOR UPDATE;",
                      "PERFORM 1 FROM public.box_card_memberships WHERE box_id=bid AND removed_at IS NULL ORDER BY card_id FOR UPDATE;")
    if name == "shipment_draft":
        s = s.replace("IF NOT FOUND OR b.status<>'active'", """IF NOT FOUND OR b.status<>'active'
                    OR (src.kind='branch' AND b.packing_mode='mixed')""")
    if name == "assert_box_card_consistency":
        s = s.replace("bc.ended_at IS NOT NULL", """b.status='written_off' OR
                (b.packing_mode='initial' AND c.service_year<>b.service_year)""")
    s = re.sub(r"FROM public.box_cycles bc WHERE bc.box_id=(\w+) AND bc.ended_at IS NULL",
               r"FROM public.box_card_memberships WHERE box_id=\1 AND removed_at IS NULL", s)
    s = re.sub(r"FROM (?:public\.)?box_cycles (?:bc|cy)\s+JOIN (?:public\.)?box_card_memberships m ON m.box_cycle_id\s*=\s*(?:bc|cy).id",
               "FROM public.box_card_memberships m", s)
    s = re.sub(r"JOIN box_cycles bc ON bc.box_id = sb.box_id AND bc.ended_at IS NULL\s+JOIN box_card_memberships m ON m.box_cycle_id = bc.id",
               "JOIN public.box_card_memberships m ON m.box_id = sb.box_id", s)
    s = re.sub(r"(?:LEFT )?JOIN (?:public\.)?box_cycles (?:bc|cy) ON (?:bc|cy).id\s*=\s*(?:bm|m).box_cycle_id", "", s)
    s = re.sub(r"AND (?:bc|cy).ended_at IS NULL", "", s)
    alias = "bm" if name in ("storage", "correct_placement", "grouped_process") else "m"
    s = re.sub(r"\b(?:bc|cy)\.box_id", alias + ".box_id", s)
    if s == definition or "box_cycles" in s or ("box_cycle_id" in s and name != "guard_box_membership_mutation"):
        raise RuntimeError("Unexpected cycle dependency in " + name)
    return s


def _install(db):
    for name in (
        "box_writeoff", "shipment_transport", "shipment_draft", "grouped_process", "grouped_cancel",
        "correct_placement", "storage", "guard_box_membership_mutation", "guard_card_placement",
        "guard_box_placement_card_placements", "assert_box_card_consistency", "assert_received_manifest",
        "assert_shipment_consistency", "rehearsal_validate_ordinary", "target_transport_object", "correct_card",
    ):
        definition = db.execute(text("""
            SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='public'::regnamespace
                AND proname=:name AND proowner=current_user::regrole
        """), {"name": "medarchive_" + name}).scalar_one()
        if name == "correct_card":
            update = "UPDATE public.cards SET full_name=normalized_name,date_of_birth=p_birth WHERE id=p_card;"
            if definition.count(update) != 1:
                raise RuntimeError("Unexpected 0029 correction")
            definition = definition.replace(update, f"""
            BEGIN
                {update}
            EXCEPTION WHEN unique_violation THEN RETURN 'conflict';
            END;""")
        else:
            definition = _links(name, definition)
        db.exec_driver_sql(definition)

    for file in ("0068_guards.sql", "0068_pack.sql", "0068_intake.sql", "0068_year.sql"):
        for statement in (SQL / file).read_text().split("-- next"):
            db.exec_driver_sql(statement.strip())
    for signature in (
        "pack(uuid,uuid,uuid,uuid[],text,boolean,integer,uuid)",
        "pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid,integer)",
        "register_card_command(uuid,uuid,text,text,date,text,text,boolean,uuid,uuid)",
        "box_year_command(uuid,uuid,integer,text,uuid,uuid)",
    ):
        fn = "public.medarchive_" + signature
        db.exec_driver_sql(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        if "_command(" in signature and db.scalar(text("SELECT to_regrole('medarchive_runtime') IS NOT NULL")):
            db.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {fn} TO medarchive_runtime")


def upgrade():
    db = op.get_bind()
    params = _evidence(db)
    db.exec_driver_sql("ALTER TABLE public.cards ADD COLUMN service_year integer")
    db.exec_driver_sql("""ALTER TABLE public.boxes ADD COLUMN service_year integer,
        ADD COLUMN packing_mode text, ADD COLUMN origin_location_id uuid REFERENCES public.locations(id),
        ADD COLUMN origin_branch_id uuid REFERENCES public.branches(id)""")
    db.exec_driver_sql("""ALTER TABLE public.box_card_memberships ADD COLUMN box_id uuid
        REFERENCES public.boxes(id) ON DELETE RESTRICT""")
    db.execute(text("""UPDATE public.cards c SET service_year=y.service_year
        FROM jsonb_to_recordset(CAST(:years AS jsonb)) y(card_id uuid,service_year integer)
        WHERE c.id=y.card_id"""), params)
    db.execute(text("""UPDATE public.boxes b SET service_year=o.service_year, packing_mode=o.mode,
        origin_location_id=o.location_id,origin_branch_id=o.branch_id
        FROM jsonb_to_recordset(CAST(:origins AS jsonb))
          o(box_id uuid,service_year integer,mode text,location_id uuid,branch_id uuid)
        WHERE b.id=o.box_id"""), params)
    db.exec_driver_sql("""UPDATE public.box_card_memberships m SET box_id=bc.box_id
        FROM public.box_cycles bc WHERE bc.id=m.box_cycle_id""")
    db.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")
    if db.scalar(text("""SELECT EXISTS(SELECT FROM public.box_card_memberships m
        JOIN public.cards c ON c.id=m.card_id JOIN public.boxes b ON b.id=m.box_id
        WHERE m.removed_at IS NULL AND b.packing_mode='initial' AND b.service_year<>c.service_year)""")):
        raise RuntimeError("0068 preflight blocked: inconsistent active years")
    db.exec_driver_sql("""ALTER TABLE public.cards ALTER service_year SET NOT NULL,
        ADD CONSTRAINT ck_card_year CHECK(service_year BETWEEN 1 AND 9999),
        ADD CONSTRAINT uq_card_identity UNIQUE(card_number,full_name,date_of_birth,service_year,origin_branch_id),
        DROP CONSTRAINT cards_card_number_key""")
    db.exec_driver_sql("""ALTER TABLE public.boxes ALTER origin_location_id SET NOT NULL,
        ALTER packing_mode SET NOT NULL, ADD CONSTRAINT ck_box_mode CHECK (
            (packing_mode='initial' AND origin_branch_id IS NOT NULL AND service_year IS NOT NULL
              AND service_year BETWEEN 1 AND 9999) OR (packing_mode='mixed' AND service_year IS NULL))""")
    db.exec_driver_sql("""ALTER TABLE public.box_card_memberships ALTER box_id SET NOT NULL,
        ALTER box_cycle_id DROP NOT NULL""")
    db.exec_driver_sql("CREATE INDEX ix_memberships_box ON public.box_card_memberships(box_id,removed_at)")
    db.exec_driver_sql("SET CONSTRAINTS ALL DEFERRED")
    _install(db)


def downgrade():
    raise RuntimeError("Restore a verified pre-upgrade backup. Direct memberships have no synthetic cycle.")
