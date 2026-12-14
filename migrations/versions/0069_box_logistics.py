"""P03/P04: switch requests, manifest and physical receipt together at a quiet boundary."""
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0069_box_logistics"
down_revision = "0068_cards_boxes"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"


def patch(name, *changes):
    """Preserve installed 0068 ownership, grants and unrelated guards. Reject drift."""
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


def request_contracts():
    patch("rehearsal_parent_guard",
          ("AND role='central_office' AND is_active", """AND role IN ('branch','central_office') AND is_active
                    AND EXISTS (SELECT FROM public.locations l WHERE l.id=NEW.requester_location_id
                        AND l.is_active AND l.kind=users.role AND l.branch_id IS NOT DISTINCT FROM users.branch_id)"""),
          ("NEW.id IS DISTINCT FROM OLD.id", """NEW.requester_location_id IS DISTINCT FROM OLD.requester_location_id
                   OR NEW.id IS DISTINCT FROM OLD.id"""),
          ("(OLD.status='processing' AND NEW.status IN ('completed','cancelled'))", """(OLD.status='processing' AND NEW.status IN ('completed','cancelled'))
                    OR (OLD.status='completed' AND NEW.status='processing' AND EXISTS (
                        SELECT FROM public.shipments sh JOIN public.shipment_boxes sb ON sb.shipment_id=sh.id
                        WHERE sh.request_id=OLD.id AND sh.boxed AND sh.status IN ('in_transit','partially_received')
                        AND sb.received_at IS NOT NULL AND public.medarchive_rehearsal_effective_box_receipt(sh.id,sb.box_id) IS NULL))"""))
    patch("guard_target_request_composition", ("IF parent_status IN", """IF TG_OP='INSERT' AND NOT EXISTS (
            SELECT FROM public.archive_requests r JOIN public.locations l ON l.id=r.requester_location_id
            JOIN public.cards c ON c.id=NEW.card_id
            WHERE r.id=NEW.request_id AND l.is_active AND (l.kind='central_office' OR l.branch_id=c.origin_branch_id)
        ) THEN RAISE EXCEPTION 'Request origin mismatch' USING ERRCODE='23514'; END IF;
        IF parent_status IN"""))
    requester = ("a.role<>'central_office'", "a.role NOT IN ('branch','central_office')")
    patch("grouped_draft", requester, ("existing_ids uuid[];", "existing_ids uuid[]; unit uuid;"),
          ("IF p_action<>'create' THEN", """SELECT id INTO unit FROM public.locations WHERE is_active
              AND kind=a.role AND branch_id IS NOT DISTINCT FROM a.branch_id FOR UPDATE;
          IF NOT FOUND THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
          IF p_action<>'create' THEN"""),
          ("OR r.status<>'draft'", "OR r.requester_location_id IS DISTINCT FROM unit OR r.status<>'draft'"),
          ("SELECT k.id,k.status", "SELECT k.origin_branch_id,k.id,k.status"),
          ("OR c.status<>'active'", "OR (a.role='branch' AND c.origin_branch_id<>a.branch_id) OR c.status<>'active'"),
          ("archive_requests(requested_by,status) VALUES(a.id,'draft')",
           "archive_requests(requested_by,status,requester_location_id) VALUES(a.id,'draft',unit)"))
    scope = """EXISTS (SELECT FROM public.locations l WHERE l.id=requester_location_id AND l.is_active
                      AND l.kind=a.role AND l.branch_id IS NOT DISTINCT FROM a.branch_id)"""
    patch("grouped_draft_command", requester, ("AND requested_by=p_actor", "AND requested_by=p_actor AND " + scope))
    patch("grouped_cancel_command", ("('central_office','archive')", "('central_office','branch','archive')"),
          ("OR r.requested_by=a.id", "OR (r.requested_by=a.id AND " + scope + ")"))
    patch("grouped_cancel", requester,
          ("OR r.requested_by IS DISTINCT FROM a.id", """OR r.requested_by IS DISTINCT FROM a.id OR NOT EXISTS (
              SELECT FROM public.locations l WHERE l.id=r.requester_location_id AND l.is_active AND l.kind=a.role
                  AND l.branch_id IS NOT DISTINCT FROM a.branch_id)"""),
          ("IF it.status='extracted' THEN", """IF it.status='extracted' THEN
                IF sh.id IS NOT NULL THEN
                    SELECT result_code INTO rc FROM public.medarchive_grouped_pack(a.id,NULL,
                        (SELECT box_id FROM public.shipment_cards WHERE shipment_id=sh.id AND card_id=it.card_id),
                        ARRAY[it.card_id],'remove',true,r.id);
                    IF rc IS DISTINCT FROM 'ok' THEN RAISE EXCEPTION 'Cannot unpack cancelled issue'; END IF;
                END IF;"""))


def route_contracts():
    patch("shipment_draft", ("src.kind NOT IN ('branch','central_office') OR dst.kind<>'archive'",
          "NOT ((src.kind IN ('branch','central_office') AND dst.kind='archive') OR (src.kind='branch' AND dst.kind='central_office'))"),
          ("src.kind='branch' AND b.packing_mode='mixed'", "src.kind='branch' AND dst.kind='archive' AND b.packing_mode='mixed'"),
          ("c.status<>'active'", "c.status<>'active' OR (src.kind='branch' AND c.origin_branch_id<>src.branch_id)"))
    patch("guard_shipment_update",
          ("source_kind = 'central_office' AND target_kind IN ('branch', 'archive')", "source_kind = 'central_office' AND target_kind = 'archive'"),
          ("source_kind = 'archive' AND target_kind = 'central_office'", "source_kind = 'archive' AND target_kind IN ('central_office','branch')"),
          ("NEW.status = 'in_transit' AND OLD.request_id IS NULL", "NEW.status IN ('in_transit','partially_received') AND NEW.boxed"),
          ("NEW.status NOT IN ('partially_received','received')", "NEW.status NOT IN ('partially_received','received','in_transit')"))
    patch("guard_transition_metadata",
          ("OLD.status='received' AND NEW.status='in_transit'", "OLD.status='received' AND NEW.status IN ('in_transit','partially_received')"),
          ("AND NEW.request_id IS NULL AND NEW.received_by", "AND NEW.boxed AND NEW.received_by"))
    patch("guard_receipt_invalidation", ("src.kind IN ('branch','central_office') AND dst.kind='archive'", "s.boxed"))
    patch("guard_object_movement", ("OLD.current_location_id IS DISTINCT FROM expected_location_id THEN",
          """OLD.current_location_id IS DISTINCT FROM expected_location_id AND NOT EXISTS (
               SELECT FROM public.shipments s JOIN public.box_receipt_invalidations i ON i.shipment_id=s.id
               WHERE s.id=NEW.current_shipment_id AND s.boxed AND s.to_location_id=OLD.current_location_id
                 AND public.medarchive_rehearsal_effective_box_receipt(s.id,i.box_id) IS NULL
                 AND ((TG_TABLE_NAME='boxes' AND OLD.id=i.box_id) OR
                      (TG_TABLE_NAME='cards' AND EXISTS (SELECT FROM public.shipment_cards sc
                       WHERE sc.shipment_id=s.id AND sc.box_id=i.box_id AND sc.card_id=OLD.id)))
            ) THEN"""))
    patch("guard_box_membership_mutation", ("AND s.status IN ('draft', 'in_transit')",
          "AND s.status IN ('draft','in_transit','partially_received') AND sb.received_at IS NULL"))
    patch("rehearsal_discrepancy", ("""s.source_kind NOT IN ('branch','central_office')
                   OR s.target_kind <> 'archive' OR s.status NOT IN ('in_transit','exception')""",
          "NOT s.boxed OR s.status NOT IN ('in_transit','partially_received')"),
          ("AND received_at IS NULL", "AND public.medarchive_rehearsal_effective_box_receipt(s.id,NEW.expected_box_id) IS NULL"))
    patch("shipment_discrepancy_command", ("'correct','reconfirm'", "'correct'"),
          ("AND s.request_id IS NULL", "AND s.boxed"))
    patch("shipment_transport_command", ("'handover','receive_box','receive'", "'handover'"))
    # Old validators remain available for the original, already closed shipments.
    for name in ("validate_target_manifest", "validate_target_receipts"):
        patch(name, ("BEGIN\n    SELECT", """BEGIN
    IF EXISTS (SELECT FROM public.shipments WHERE id=p_shipment_id AND boxed) THEN
        PERFORM public.medarchive_validate_cargo(p_shipment_id);
        RETURN;
    END IF;
    SELECT"""))
    patch("rehearsal_validate_ordinary", ("IF s.source_kind = 'archive'", """IF s.boxed THEN
                    PERFORM public.medarchive_validate_cargo(sid);
                    RETURN NULL;
                END IF;
                IF s.source_kind = 'archive'"""))


def upgrade():
    db = op.get_bind()
    db.exec_driver_sql("""LOCK TABLE public.shipments,public.shipment_cards,public.shipment_boxes,
        public.archive_requests,public.archive_request_items,public.boxes,public.cards,
        public.box_card_memberships,public.box_receipt_invalidations,public.shipment_discrepancies
        IN ACCESS EXCLUSIVE MODE""")
    if db.scalar(text("""SELECT EXISTS(SELECT FROM public.shipments WHERE status NOT IN ('received','cancelled'))
        OR EXISTS(SELECT FROM public.archive_requests WHERE status NOT IN ('completed','cancelled'))
        OR EXISTS(SELECT FROM public.archive_request_items WHERE reservation_active)
        OR EXISTS(SELECT FROM public.cards WHERE current_shipment_id IS NOT NULL)
        OR EXISTS(SELECT FROM public.boxes WHERE current_shipment_id IS NOT NULL)
        OR EXISTS(SELECT FROM public.shipment_boxes b JOIN public.shipments s ON s.id=b.shipment_id
            WHERE s.status='received' AND public.medarchive_rehearsal_effective_box_receipt(s.id,b.box_id) IS NULL)""")):
        raise RuntimeError("0069 preflight blocked: open shipment, request, reservation or transit")
    db.exec_driver_sql("SELECT public.medarchive_validate_target_receipts(id) FROM public.shipments")
    db.exec_driver_sql("SELECT public.medarchive_validate_request_reservation(id) FROM public.archive_requests")
    db.exec_driver_sql("ALTER TABLE public.shipments ADD COLUMN boxed boolean NOT NULL DEFAULT false")
    db.exec_driver_sql("ALTER TABLE public.shipments ALTER COLUMN boxed SET DEFAULT true")
    db.exec_driver_sql("ALTER TABLE public.archive_requests ADD COLUMN requester_location_id uuid REFERENCES public.locations(id)")
    db.exec_driver_sql("CREATE INDEX ix_requester_unit ON public.archive_requests(requester_location_id,status)")
    db.exec_driver_sql("CREATE INDEX ix_cargo_box ON public.shipment_cards(shipment_id,box_id)")
    for file in ("guards", "dispatch", "receipt"):
        for sql in (SQL / f"0069_{file}.sql").read_text().split("-- next"):
            db.exec_driver_sql(sql.strip())
    request_contracts()
    route_contracts()
    for sig in ("validate_cargo(uuid)", "finish_delivery(uuid,uuid)", "dispatch(uuid,uuid)",
                "receive_box_command(uuid,uuid,uuid,integer,boolean,uuid,uuid)",
                "grouped_fulfill_command(uuid,text,uuid,uuid,uuid,jsonb,uuid,uuid)",
                "grouped_fulfill(uuid,text,uuid,uuid,uuid,jsonb)"):
        func = "public.medarchive_" + sig
        db.exec_driver_sql(f"REVOKE ALL ON FUNCTION {func} FROM PUBLIC")
        if "_command(" in sig and db.scalar(text("SELECT to_regrole('medarchive_runtime') IS NOT NULL")):
            db.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {func} TO medarchive_runtime")


def downgrade():
    raise RuntimeError("Restore the verified pre-0069 backup with the matching application.")
