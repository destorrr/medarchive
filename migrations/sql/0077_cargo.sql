CREATE OR REPLACE FUNCTION public.medarchive_validate_cargo(sid uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    sh public.shipments%ROWTYPE;
    outstanding_boxes jsonb;
    pending integer;
    total integer;
BEGIN
    SELECT * INTO sh FROM public.shipments WHERE id=sid FOR UPDATE;
    IF NOT FOUND OR NOT sh.boxed THEN RAISE EXCEPTION 'Missing boxed shipment' USING ERRCODE='23514'; END IF;
    IF sh.status='cancelled' THEN RETURN; END IF;
    IF sh.status='draft' AND sh.request_id IS NULL AND NOT EXISTS (
        SELECT FROM public.shipment_cards WHERE shipment_id=sid
    ) THEN RETURN; END IF;

    -- The stable helper still checks invalidations and rejects double receipts.
    -- Keep only this invocation's outstanding box set, indexed by UUID text.
    SELECT count(*), coalesce(jsonb_object_agg(box_id::text, true) FILTER
        (WHERE public.medarchive_rehearsal_effective_box_receipt(sid,box_id) IS NULL), '{}'::jsonb)
        INTO total,outstanding_boxes FROM public.shipment_boxes WHERE shipment_id=sid;
    SELECT count(*) INTO pending FROM jsonb_object_keys(outstanding_boxes);
    IF total=0 OR EXISTS (
        SELECT FROM public.shipment_boxes sb JOIN public.boxes b ON b.id=sb.box_id
        WHERE sb.shipment_id=sid AND (
            NOT EXISTS (SELECT FROM public.shipment_cards sc WHERE sc.shipment_id=sid AND sc.box_id=sb.box_id)
            OR (sb.received_at IS NOT NULL AND (sh.handed_over_at IS NULL OR sb.received_at<sh.handed_over_at))
            OR (sh.handed_over_at IS NOT NULL AND
                (outstanding_boxes ? b.id::text)
                    IS DISTINCT FROM (b.current_shipment_id IS NOT DISTINCT FROM sid))
            OR ((outstanding_boxes ? b.id::text) AND EXISTS (
                SELECT FROM public.box_card_memberships m WHERE m.box_id=b.id AND m.removed_at IS NULL
                AND NOT EXISTS (SELECT FROM public.shipment_cards sc WHERE sc.shipment_id=sid
                                AND sc.box_id=b.id AND sc.card_id=m.card_id)))
            OR (NOT (outstanding_boxes ? b.id::text) AND NOT EXISTS (
                SELECT FROM public.domain_events e WHERE e.aggregate_type='shipment' AND e.aggregate_id=sid
                AND e.event_type='shipment.box_received' AND e.payload->>'box_id'=b.id::text
                AND (e.payload->>'actual')::integer=(SELECT count(*) FROM public.shipment_cards sc
                                                      WHERE sc.shipment_id=sid AND sc.box_id=b.id)
                AND e.payload->'composition_mismatch'='false'::jsonb
                AND NOT EXISTS (SELECT FROM public.box_receipt_invalidations inv WHERE inv.receipt_event_id=e.id)))
        )
    ) THEN RAISE EXCEPTION 'Inconsistent box manifest or receipt' USING ERRCODE='23514'; END IF;

    IF EXISTS (
        SELECT FROM public.shipment_cards sc JOIN public.cards c ON c.id=sc.card_id
        LEFT JOIN public.shipment_boxes sb ON sb.shipment_id=sid AND sb.box_id=sc.box_id
        LEFT JOIN public.archive_request_items i ON i.id=sc.request_item_id
        WHERE sc.shipment_id=sid AND (
            sb.box_id IS NULL OR sc.received_at IS DISTINCT FROM sb.received_at
            OR sc.received_by IS DISTINCT FROM sb.received_by
            OR (sh.request_id IS NULL)<>(sc.request_item_id IS NULL)
            OR (sh.request_id IS NOT NULL AND (i.request_id IS DISTINCT FROM sh.request_id
              OR i.card_id IS DISTINCT FROM c.id OR i.status IS DISTINCT FROM
                CASE WHEN sh.status='draft' THEN 'extracted' WHEN (outstanding_boxes ? sc.box_id::text) THEN 'issued_pending_receipt' ELSE 'completed' END))
            OR ((outstanding_boxes ? sc.box_id::text) AND NOT EXISTS (SELECT FROM public.box_card_memberships m
                WHERE m.box_id=sc.box_id AND m.card_id=sc.card_id AND m.removed_at IS NULL))
            OR (sh.handed_over_at IS NOT NULL AND (outstanding_boxes ? sc.box_id::text) IS DISTINCT FROM (c.current_shipment_id IS NOT DISTINCT FROM sid))
        )
    ) OR EXISTS (
        SELECT FROM public.archive_request_items i WHERE i.request_id=sh.request_id AND (
            i.status='pending' OR (i.status IN ('extracted','issued_pending_receipt','completed')
            AND NOT EXISTS (SELECT FROM public.shipment_cards sc WHERE sc.shipment_id=sid AND sc.request_item_id=i.id)))
    ) THEN RAISE EXCEPTION 'Cargo and request differ' USING ERRCODE='23514'; END IF;
    IF (sh.status='received' AND pending>0)
       OR (sh.status='partially_received' AND (pending=0 OR pending=total))
       OR (sh.status='in_transit' AND sh.request_id IS NOT NULL AND pending BETWEEN 1 AND total-1)
       OR (sh.status<>'received' AND pending=0 AND NOT EXISTS (
            SELECT FROM public.shipment_discrepancies d WHERE d.shipment_id=sid AND NOT EXISTS (
                SELECT FROM public.domain_events e WHERE e.aggregate_id=sid AND e.event_type='shipment.discrepancy_resolved'
                    AND e.payload->>'discrepancy_id'=d.id::text)))
    THEN RAISE EXCEPTION 'Shipment progress conflicts with receipts' USING ERRCODE='23514'; END IF;
END $$;
