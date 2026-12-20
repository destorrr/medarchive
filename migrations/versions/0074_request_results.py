"""P08-FIX-01. Physical picking, persistent missing cards and replaceable drafts."""
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0074_request_results"
down_revision = "0073_archive_issue"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"


def patch(name, *changes):
    """Preserve the installed function's owner, privileges and unchanged guards."""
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
    run = db.exec_driver_sql
    run("""LOCK TABLE public.shipments, public.shipment_cards, public.shipment_boxes,
           public.archive_requests, public.archive_request_items, public.cards,
           public.box_card_memberships, public.boxes IN ACCESS EXCLUSIVE MODE""")
    # 0073 extracted before reporting absence. Never invent physical membership on upgrade.
    if db.scalar(text("""
        SELECT EXISTS (
            SELECT FROM public.archive_request_items i JOIN public.cards c ON c.id=i.card_id
            LEFT JOIN public.locations l ON l.id=c.current_location_id
            WHERE i.status='not_found' AND (l.kind IS DISTINCT FROM 'archive'
                OR c.status<>'active' OR c.custody_status<>'available'
                OR (i.source_membership_id IS NOT NULL AND NOT EXISTS (
                    SELECT FROM public.box_card_memberships m WHERE m.card_id=i.card_id AND m.removed_at IS NULL))
                OR EXISTS (SELECT FROM public.archive_request_items j WHERE j.id<>i.id
                    AND j.card_id=i.card_id AND (j.reservation_active OR j.status='not_found')))
        )
    """)):
        raise RuntimeError("0074 blocked: reconcile ambiguous 0073 missing cards before upgrade")
    run("ALTER TABLE public.shipments DROP CONSTRAINT uq_shipments_request_id")
    run("""CREATE UNIQUE INDEX uq_shipments_request_id ON public.shipments(request_id)
           WHERE request_id IS NOT NULL AND status<>'cancelled'""")
    run("""CREATE UNIQUE INDEX uq_request_handed_over ON public.shipments(request_id)
           WHERE request_id IS NOT NULL AND handed_over_at IS NOT NULL""")
    run("""ALTER TABLE public.shipment_cards DROP CONSTRAINT uq_shipment_cards_request_item,
           ADD CONSTRAINT uq_shipment_cards_request_item UNIQUE(shipment_id,request_item_id)""")
    run("""CREATE INDEX ix_missing_cards ON public.archive_request_items(card_id)
           WHERE status='not_found' AND reservation_active""")
    patch("validate_request_reservation",
          ("('extracted', 'removed_by_archive'", "('pending', 'extracted', 'removed_by_archive'"),
          ("""(parent_status IN ('draft', 'submitted', 'processing')
                         AND i.status <> 'removed_by_central_office')""", """(
                            (parent_status IN ('draft', 'submitted', 'processing')
                             AND i.status <> 'removed_by_central_office')
                            OR (i.status='not_found' AND NOT EXISTS (
                                SELECT FROM public.domain_events e WHERE e.aggregate_type='archive_request'
                                AND e.aggregate_id=p_request_id AND e.event_type='archive_request.card_located'
                                AND e.payload->>'item_id'=i.id::text))
                        )"""))
    patch("rehearsal_parent_fulfillment", ("WHERE request_id=pid;", "WHERE request_id=pid AND status<>'cancelled';"))
    patch("check_p09_manifest_deferred",
          ("WHERE request_id = parent_key;", "WHERE request_id = parent_key AND status<>'cancelled';"),
          ("IF shipment_status = 'draft' THEN", """IF shipment_status='cancelled' THEN
                PERFORM public.medarchive_validate_issue(shipment_key);
                RETURN NULL;
            END IF;
            IF shipment_status = 'draft' THEN"""),
          ("OR (shipment_status = 'cancelled' AND parent_status <> 'cancelled')", ""))
    patch("validate_issue", ("IF sh.request_id IS NULL", """IF sh.status='cancelled' THEN
        -- The immutable snapshot still links every card to the same parent and item.
        -- Its results can change independently after a return to processing.
        IF sh.boxed OR sh.request_id IS NULL OR sh.handed_over_at IS NOT NULL OR expected=0
           OR first_receipt.occurred_at IS NOT NULL
           OR EXISTS (SELECT FROM public.shipment_boxes WHERE shipment_id=sid)
           OR EXISTS (SELECT FROM public.shipment_cards sc
                LEFT JOIN public.archive_request_items i ON i.id=sc.request_item_id
                WHERE sc.shipment_id=sid AND (sc.box_id IS NOT NULL OR sc.received_at IS NOT NULL
                    OR i.card_id IS DISTINCT FROM sc.card_id OR i.request_id IS DISTINCT FROM sh.request_id))
           OR NOT EXISTS (SELECT FROM public.domain_events e WHERE e.aggregate_type='shipment'
                AND e.aggregate_id=sid AND e.event_type='shipment.cancelled')
        THEN RAISE EXCEPTION 'Invalid cancelled issue' USING ERRCODE='23514'; END IF;
        RETURN;
    END IF;
    IF sh.request_id IS NULL"""))
    patch("grouped_cancel",
          ("WHERE request_id=r.id FOR UPDATE", "WHERE request_id=r.id AND status<>'cancelled' FOR UPDATE"),
          ("WHERE request_id=r.id AND reservation_active;", "WHERE request_id=r.id AND reservation_active AND status<>'not_found';"))
    patch("grouped_fulfill_command", ("'create','courier','handover'", "'create','courier','handover','reopen'"))
    patch("grouped_fulfill",
          # Match processing/cancellation: lock the parent before locations.
          ("WHERE kind='archive' AND is_active FOR UPDATE;", "WHERE kind='archive' AND is_active;"),
          ("IF NOT FOUND OR NOT EXISTS (SELECT FROM public.locations WHERE id=r.requester_location_id",
           """IF NOT FOUND OR (p_request IS NOT NULL AND p_request<>r.id)
             OR NOT EXISTS (SELECT FROM public.locations WHERE id=src AND is_active FOR UPDATE)
             OR NOT EXISTS (SELECT FROM public.locations WHERE id=r.requester_location_id"""),
          ("WHERE request_id=r.id) THEN", "WHERE request_id=r.id AND status<>'cancelled') THEN"),
          ("SELECT full_name INTO label", """IF p_action='reopen' THEN
        IF p_request IS DISTINCT FROM r.id THEN RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN; END IF;
        UPDATE public.shipments SET status='cancelled',cancelled_by=p_actor,cancelled_at=clock_timestamp()
            WHERE id=p_ship;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES ('shipment.cancelled','shipment',p_ship,p_actor,
                    jsonb_build_object('request_id',r.id,'reason','Возврат к обработке')),
               ('archive_request.processing_resumed','archive_request',r.id,p_actor,
                    jsonb_build_object('shipment_id',p_ship,'shipment_number',sh.shipment_number));
        RETURN QUERY SELECT 'ok'::text,p_ship; RETURN;
    END IF;
    SELECT full_name INTO label"""))
    patch("issue_receipt_command",
          ("WHERE request_id=sh.request_id AND reservation_active;",
           "WHERE request_id=sh.request_id AND reservation_active AND status<>'not_found';"),
          ("WHERE correction_of_event_id=p_event", """WHERE correction_of_event_id=p_event
              OR (aggregate_type='shipment' AND aggregate_id=p_ship AND event_type='shipment.receipt_corrected')"""),
          ("-- Also catch round trips", """IF EXISTS (SELECT FROM public.domain_events WHERE aggregate_type='archive_request'
            AND aggregate_id=sh.request_id AND event_type='archive_request.card_located' AND id>p_event)
        THEN RETURN rejection || jsonb_build_object('result_code','subsequent'); END IF;
        -- Also catch round trips"""))
    patch("pack", ("IF p_action<>'create' THEN", """IF p_action='add' AND EXISTS (
            SELECT FROM public.box_card_memberships bm JOIN public.archive_request_items i ON i.card_id=bm.card_id
            WHERE bm.box_id=p_box AND bm.removed_at IS NULL AND i.status='not_found' AND i.reservation_active
        ) AND NOT EXISTS (
            -- Returning an extracted sibling to its own box is not reuse.
            SELECT FROM public.archive_request_items i JOIN public.box_card_memberships bm ON bm.id=i.source_membership_id
            WHERE i.request_id=p_request AND i.status='extracted' AND i.card_id=p_cards[1] AND bm.box_id=p_box
        ) THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'create' THEN"""))
    patch("grouped_process_command", ("'not_found','complete_empty'", "'not_found','complete_empty','locate'"))
    for sql in (SQL / "0074_processing.sql").read_text().split("-- next"):
        run(sql.strip())
    signature = "public.medarchive_grouped_found_command(uuid,uuid,uuid[],uuid,uuid)"
    run(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    if db.scalar(text("SELECT to_regrole('medarchive_runtime') IS NOT NULL")):
        run(f"GRANT EXECUTE ON FUNCTION {signature} TO medarchive_runtime")
    patch("shipment_draft",
          ("dst.kind='archive' AND b.packing_mode='mixed'", "(dst.kind='archive')<>(b.packing_mode='initial')"),
          ("p_source:=sh.from_location_id;", """IF p_target IS NOT NULL AND p_target<>sh.to_location_id THEN
                RETURN QUERY SELECT 'route'::text,NULL::uuid; RETURN;
            END IF;
            p_source:=sh.from_location_id;"""))
    patch("dispatch", ("dst.kind='archive' AND b.packing_mode<>'initial'", "(dst.kind='archive')<>(b.packing_mode='initial')"),
          ("WHERE id=sh.courier_id FOR UPDATE", "WHERE id=sh.courier_id AND is_active FOR UPDATE"))
    patch("guard_archive_box_issue", ("(s.request_id IS NULL OR b.packing_mode='mixed')", """s.request_id IS NULL
          AND NOT EXISTS (SELECT FROM public.locations src CROSS JOIN public.locations dst
            WHERE src.id=s.from_location_id AND dst.id=s.to_location_id AND src.kind='branch'
            AND (dst.kind='archive')<>(b.packing_mode='initial'))"""))
    run("""UPDATE public.archive_request_items SET reservation_active=true
           WHERE status='not_found' AND NOT reservation_active""")


def downgrade():
    raise RuntimeError("Restore a verified pre-0074 backup with its matching application.")
