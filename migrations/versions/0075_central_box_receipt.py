"""P08-FIX-02: unpack and retire branch-to-central transport boxes on receipt.

Only new effective receipts are changed; existing physical stock is not inferred.
"""
from alembic import op
from sqlalchemy import text

revision = "0075_central_box_receipt"
down_revision = "0074_request_results"
branch_labels = depends_on = None


def patch(name, *changes):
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
    op.get_bind().exec_driver_sql("""LOCK TABLE public.shipments, public.shipment_boxes,
        public.shipment_cards, public.boxes, public.cards, public.box_card_memberships,
        public.box_receipt_invalidations IN ACCESS EXCLUSIVE MODE""")
    patch("receive_box_command",
          ("    expected integer;", "    expected integer;\n    receipt_id bigint;\n    extracted integer;"),
          ("""            VALUES('shipment.box_received','shipment',p_ship,p_actor,ts,payload),
                  ('box.shipment_received','box',p_box,p_actor,ts,payload||jsonb_build_object('to_location_id',sh.to_location_id));""",
           """            VALUES('shipment.box_received','shipment',p_ship,p_actor,ts,payload) RETURNING id INTO receipt_id;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            VALUES('box.shipment_received','box',p_box,p_actor,ts,payload||jsonb_build_object('to_location_id',sh.to_location_id));"""),
          ("        PERFORM public.medarchive_finish_delivery(p_ship,p_actor);", """
        IF EXISTS (SELECT FROM public.locations src CROSS JOIN public.locations dst
            WHERE src.id=sh.from_location_id AND src.kind='branch'
              AND dst.id=sh.to_location_id AND dst.kind='central_office') THEN
            -- Box and manifest cards are already locked and validated; close the
            -- membership only after the receipt and physical movement are recorded.
            WITH closed AS (
                UPDATE public.box_card_memberships bm SET removed_at=ts,removed_by=p_actor
                FROM public.shipment_cards sc
                WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND bm.box_id=p_box
                  AND bm.card_id=sc.card_id AND bm.removed_at IS NULL
                RETURNING bm.id,bm.card_id
            )
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                SELECT 'card.removed_from_box','card',card_id,p_actor,ts,
                    payload||jsonb_build_object('receipt_event_id',receipt_id,'membership_id',id,
                                               'location_id',sh.to_location_id,'automatic',true)
                FROM closed;
            GET DIAGNOSTICS extracted=ROW_COUNT;
            IF extracted<>expected OR EXISTS (SELECT FROM public.box_card_memberships
                WHERE box_id=p_box AND removed_at IS NULL) THEN
                RAISE EXCEPTION 'Incomplete receipt extraction' USING ERRCODE='23514';
            END IF;
            UPDATE public.boxes SET status='written_off',updated_at=ts WHERE id=p_box AND status='active';
            IF NOT FOUND THEN RAISE EXCEPTION 'Invalid transport box status' USING ERRCODE='23514'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                VALUES('box.written_off','box',p_box,p_actor,ts,
                    payload||jsonb_build_object('receipt_event_id',receipt_id,'automatic',true,
                                               'location_id',sh.to_location_id));
        END IF;
        PERFORM public.medarchive_finish_delivery(p_ship,p_actor);"""))
    patch("shipment_discrepancy",
          ("        correction_id bigint;", "        correction_id bigint;\n        auto_writeoff_id bigint;"),
          ("            IF b.status<>'active' OR b.current_location_id IS DISTINCT FROM dst.id", """
            SELECT w.id INTO auto_writeoff_id FROM public.domain_events w
                WHERE src.kind='branch' AND dst.kind='central_office'
                  AND w.aggregate_type='box' AND w.aggregate_id=p_box AND w.event_type='box.written_off'
                  AND w.payload->'automatic'='true'::jsonb AND w.payload->>'receipt_event_id'=p_event::text
                  AND w.payload->>'shipment_id'=p_ship::text AND w.occurred_at=e.occurred_at;
            IF auto_writeoff_id IS NOT NULL AND (
                b.status<>'written_off' OR b.updated_at IS DISTINCT FROM e.occurred_at
                OR EXISTS (SELECT FROM public.domain_events w WHERE w.aggregate_type='box'
                    AND w.aggregate_id=p_box AND w.id>auto_writeoff_id)
                OR EXISTS (SELECT FROM public.shipment_cards sc JOIN public.cards k ON k.id=sc.card_id
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND (
                        k.updated_at IS DISTINCT FROM e.occurred_at
                        OR k.current_shipment_id IS NOT NULL
                        OR EXISTS (SELECT FROM public.domain_events ce WHERE ce.aggregate_type='card'
                            AND ce.aggregate_id=k.id AND ce.id>auto_writeoff_id)
                        OR EXISTS (SELECT FROM public.box_card_memberships bm WHERE bm.card_id=k.id
                            AND (bm.removed_at IS NULL OR bm.added_at>e.occurred_at OR bm.removed_at>e.occurred_at))
                        OR NOT EXISTS (SELECT FROM public.box_card_memberships bm
                            JOIN public.domain_events ce ON ce.payload->>'membership_id'=bm.id::text
                            WHERE bm.box_id=p_box AND bm.card_id=k.id AND bm.removed_at=e.occurred_at
                              AND ce.aggregate_type='card' AND ce.aggregate_id=k.id
                              AND ce.event_type='card.removed_from_box'
                              AND ce.payload->>'receipt_event_id'=p_event::text)
                        OR EXISTS (SELECT FROM public.card_writeoff_requests w WHERE w.card_id=k.id
                            AND w.requested_at>e.occurred_at)
                    ))
            ) THEN RETURN 'box'; END IF;
            IF (auto_writeoff_id IS NULL AND b.status<>'active')
                OR b.current_location_id IS DISTINCT FROM dst.id"""),
          ("""OR NOT EXISTS (SELECT FROM public.box_card_memberships mm
                          WHERE mm.box_id=p_box AND mm.card_id=k.id AND mm.removed_at IS NULL)""",
           """OR (auto_writeoff_id IS NULL AND NOT EXISTS (SELECT FROM public.box_card_memberships mm
                          WHERE mm.box_id=p_box AND mm.card_id=k.id AND mm.removed_at IS NULL))"""),
          ("""            UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=clock_timestamp() WHERE id=p_box;""",
           """            IF auto_writeoff_id IS NOT NULL THEN
                -- New membership intervals, never reopen or delete the original ones.
                INSERT INTO public.box_card_memberships(box_id,card_id,added_at,added_by)
                    SELECT p_box,sc.card_id,clock_timestamp(),a.id FROM public.shipment_cards sc
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,correction_of_event_id,payload)
                    VALUES('box.writeoff_reversed','box',p_box,a.id,auto_writeoff_id,
                        jsonb_build_object('shipment_id',p_ship,'box_id',p_box,'receipt_event_id',p_event,
                                           'correction_event_id',correction_id,'reason_code',p_reason));
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    SELECT 'card.receipt_corrected','card',sc.card_id,a.id,
                        jsonb_build_object('shipment_id',p_ship,'box_id',p_box,'original_event_id',p_event,
                                           'correction_event_id',correction_id,'reason_code',p_reason)
                    FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship AND sc.box_id=p_box;
            END IF;
            UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=p_ship,
                status=CASE WHEN auto_writeoff_id IS NOT NULL THEN 'active' ELSE status END,
                updated_at=clock_timestamp() WHERE id=p_box;"""))
    patch("identity_guard",
          ("OR OLD.status='written_off') THEN",
           """OR (OLD.status='written_off' AND NOT (
                NEW.status='active' AND OLD.current_shipment_id IS NULL AND NEW.current_location_id IS NULL
                AND NEW.current_shipment_id IS NOT NULL AND EXISTS (
                    SELECT FROM public.box_receipt_invalidations inv
                    JOIN public.shipments sh ON sh.id=inv.shipment_id
                    JOIN public.locations src ON src.id=sh.from_location_id
                    JOIN public.locations dst ON dst.id=sh.to_location_id
                    JOIN public.domain_events w ON w.aggregate_type='box' AND w.aggregate_id=inv.box_id
                        AND w.event_type='box.written_off' AND w.payload->'automatic'='true'::jsonb
                        AND w.payload->>'receipt_event_id'=inv.receipt_event_id::text
                        AND w.payload->>'shipment_id'=sh.id::text
                    JOIN public.domain_events rev ON rev.correction_of_event_id=w.id
                        AND rev.aggregate_type='box' AND rev.aggregate_id=inv.box_id
                        AND rev.event_type='box.writeoff_reversed'
                        AND rev.payload->>'correction_event_id'=inv.correction_event_id::text
                    WHERE inv.box_id=OLD.id AND sh.id=NEW.current_shipment_id AND sh.boxed
                        AND src.kind='branch' AND dst.kind='central_office'
                        AND sh.to_location_id=OLD.current_location_id
                        AND w.occurred_at=OLD.updated_at
                        AND public.medarchive_rehearsal_effective_box_receipt(sh.id,OLD.id) IS NULL
                        AND rev.id=(SELECT max(id) FROM public.domain_events
                            WHERE aggregate_type='box' AND aggregate_id=OLD.id)
                )
           ))) THEN"""))


def downgrade():
    raise RuntimeError("Restore a verified pre-0075 backup with its matching application.")
