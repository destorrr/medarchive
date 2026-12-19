"""P08. A request issues one manifest of loose cards to its originating unit."""
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0073_archive_issue"
down_revision = "0072_history_view"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"


def patch(name, *changes):
    """Retain the installed guards, ownership and ACL. Fail closed on drift."""
    db = op.get_bind()
    body = db.execute(text("""
        SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='public'::regnamespace
        AND proname=:name AND proowner=current_user::regrole
    """), {"name": "medarchive_" + name}).scalar_one()
    for old, new in changes:
        if body.count(old) != 1:
            raise RuntimeError(f"Unexpected definition: {name}, {old}")
        body = body.replace(old, new)
    db.exec_driver_sql(body)


def upgrade():
    db = op.get_bind()
    db.exec_driver_sql("""LOCK TABLE public.shipments,public.shipment_cards,public.shipment_boxes,
        public.archive_requests,public.archive_request_items,public.cards IN ACCESS EXCLUSIVE MODE""")
    if db.scalar(text("SELECT EXISTS(SELECT FROM public.shipments WHERE boxed AND request_id IS NOT NULL)")):
        raise RuntimeError("0073 blocked: unexpected boxed archive issues. No conversion or deletion performed.")
    for file in ("guards", "dispatch", "receipt"):
        for sql in (SQL / f"0073_{file}.sql").read_text().split("-- next"):
            db.exec_driver_sql(sql.strip())

    # The item's source changes on a later restore. Retain the first extraction for F34.
    patch("grouped_process", (
        "'archive_request.item_extracted','archive_request',r.id,a.id,'{}'::jsonb",
        "'archive_request.item_extracted','archive_request',r.id,a.id,"
        "jsonb_build_object('item_id',i.id,'source_membership_id',membership_id)"))
    patch("grouped_cancel", ("OR reason_text='' THEN RETURN 'reason'",
                             "OR reason_text !~ '[^[:space:]]' THEN RETURN 'reason'"), ("""                IF sh.id IS NOT NULL THEN
                    SELECT result_code INTO rc FROM public.medarchive_grouped_pack(a.id,NULL,
                        (SELECT box_id FROM public.shipment_cards WHERE shipment_id=sh.id AND card_id=it.card_id),
                        ARRAY[it.card_id],'remove',true,r.id);
                    IF rc IS DISTINCT FROM 'ok' THEN RAISE EXCEPTION 'Cannot unpack cancelled issue'; END IF;
                END IF;""", ""))
    patch("guard_shipment_update", ("NEW.status IN ('in_transit','partially_received') AND NEW.boxed", """
        (NEW.status='in_transit' AND NOT NEW.boxed AND public.medarchive_issue_reopened(OLD.id))
        OR NEW.status IN ('in_transit','partially_received') AND NEW.boxed"""))
    patch("guard_transition_metadata",
          ("AND NEW.boxed AND NEW.received_by", "AND NEW.received_by"),
          ("AND NEW.received_at IS NULL AND EXISTS (", """AND NEW.received_at IS NULL AND (
                    (NOT NEW.boxed AND public.medarchive_issue_reopened(OLD.id)) OR NEW.boxed AND EXISTS ("""),
          (") AND EXISTS (\n                    SELECT 1 FROM public.domain_events ev",
           ")) AND EXISTS (\n                    SELECT 1 FROM public.domain_events ev"))
    patch("guard_object_movement", ("OLD.current_location_id IS DISTINCT FROM expected_location_id AND NOT EXISTS (",
          """OLD.current_location_id IS DISTINCT FROM expected_location_id AND NOT EXISTS (
               SELECT FROM public.shipments s JOIN public.shipment_cards sc ON sc.shipment_id=s.id
               WHERE TG_TABLE_NAME='cards' AND s.id=NEW.current_shipment_id AND NOT s.boxed
                 AND s.to_location_id=OLD.current_location_id AND sc.card_id=OLD.id
                 AND s.status='in_transit' AND public.medarchive_issue_reopened(s.id)
            ) AND NOT EXISTS ("""))
    patch("rehearsal_parent_guard", ("""SELECT FROM public.shipments sh JOIN public.shipment_boxes sb ON sb.shipment_id=sh.id
                        WHERE sh.request_id=OLD.id AND sh.boxed AND sh.status IN ('in_transit','partially_received')
                        AND sb.received_at IS NOT NULL AND public.medarchive_rehearsal_effective_box_receipt(sh.id,sb.box_id) IS NULL""",
          """SELECT FROM public.shipments sh WHERE sh.request_id=OLD.id AND NOT sh.boxed
                        AND sh.status='in_transit' AND public.medarchive_issue_reopened(sh.id)"""))
    patch("target_transport_object", ("SELECT EXISTS (", """SELECT EXISTS (
        SELECT FROM public.shipments s JOIN public.shipment_cards sc ON sc.shipment_id=s.id
        WHERE p_kind='cards' AND sc.card_id=p_object AND s.id=p_shipment AND NOT s.boxed
          AND s.handed_over_at IS NOT NULL AND (s.status='received')=p_received
    ) OR EXISTS ("""))
    for sig in ("issue_reopened(uuid)", "validate_issue(uuid)", "grouped_fulfill(uuid,text,uuid,uuid,uuid)",
                "grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid,uuid)",
                "issue_receipt_command(uuid,uuid,integer,boolean,bigint,text,uuid,uuid)"):
        func = "public.medarchive_" + sig
        db.exec_driver_sql(f"REVOKE ALL ON FUNCTION {func} FROM PUBLIC")
        if "_command(" in sig and db.scalar(text("SELECT to_regrole('medarchive_runtime') IS NOT NULL")):
            db.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {func} TO medarchive_runtime")


def downgrade():
    raise RuntimeError("Restore the verified pre-0073 backup with the matching application.")
