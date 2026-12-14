CREATE OR REPLACE FUNCTION public.medarchive_rehearsal_route_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT NEW.boxed OR (TG_OP='UPDATE' AND NOT OLD.boxed) OR NOT EXISTS (
        SELECT FROM public.locations src CROSS JOIN public.locations dst
        WHERE src.id=NEW.from_location_id AND dst.id=NEW.to_location_id AND (
            (NEW.request_id IS NULL AND (
                (src.kind IN ('branch','central_office') AND dst.kind='archive')
                OR (src.kind='branch' AND dst.kind='central_office')))
            OR (src.kind='archive' AND dst.kind IN ('central_office','branch') AND EXISTS (
                SELECT FROM public.archive_requests r WHERE r.id=NEW.request_id AND r.requester_location_id=dst.id))
        )
    ) THEN RAISE EXCEPTION 'Invalid route or legacy shipment mutation' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_guard_archive_central_route_manifest() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF (NEW.from_location_id,NEW.to_location_id) IS DISTINCT FROM (OLD.from_location_id,OLD.to_location_id)
       AND EXISTS (SELECT FROM public.shipment_boxes WHERE shipment_id=OLD.id)
    THEN RAISE EXCEPTION 'Cannot reroute selected cargo' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_guard_archive_box_issue() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.shipments s JOIN public.boxes b ON b.id=NEW.box_id
        WHERE s.id=NEW.shipment_id AND s.boxed AND (s.request_id IS NULL OR b.packing_mode='mixed'))
    THEN RAISE EXCEPTION 'Expected registered shipping box' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_guard_card_external_custody() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NEW.box_id IS NULL OR NOT EXISTS (
        SELECT FROM public.cards c JOIN public.shipments s ON s.id=NEW.shipment_id
        WHERE c.id=NEW.card_id AND c.custody_status='available' AND s.boxed
        AND ((s.request_id IS NULL)=(NEW.request_item_id IS NULL))
    ) THEN RAISE EXCEPTION 'Unboxed, external or unlinked card' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_target_transport_object(
    p_kind text,p_object uuid,p_shipment uuid,p_received boolean
) RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM public.shipments s JOIN public.shipment_boxes b ON b.shipment_id=s.id
        WHERE s.id=p_shipment AND s.boxed AND s.handed_over_at IS NOT NULL
          AND (public.medarchive_rehearsal_effective_box_receipt(s.id,b.box_id) IS NOT NULL)=p_received
          AND ((p_kind='boxes' AND b.box_id=p_object) OR (p_kind='cards' AND EXISTS (
              SELECT FROM public.shipment_cards c WHERE c.shipment_id=s.id AND c.box_id=b.box_id AND c.card_id=p_object)))
    )
$$;
-- next
CREATE FUNCTION public.medarchive_validate_cargo(sid uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    sh public.shipments%ROWTYPE;
    pending integer;
    total integer;
BEGIN
    SELECT * INTO sh FROM public.shipments WHERE id=sid FOR UPDATE;
    IF NOT FOUND OR NOT sh.boxed THEN RAISE EXCEPTION 'Missing boxed shipment' USING ERRCODE='23514'; END IF;
    IF sh.status='cancelled' THEN RETURN; END IF;
    IF sh.status='draft' AND sh.request_id IS NULL AND NOT EXISTS (
        SELECT FROM public.shipment_cards WHERE shipment_id=sid
    ) THEN RETURN; END IF;

    SELECT count(*),count(*) FILTER (WHERE public.medarchive_rehearsal_effective_box_receipt(sid,box_id) IS NULL)
        INTO total,pending FROM public.shipment_boxes WHERE shipment_id=sid;
    IF total=0 OR EXISTS (
        SELECT FROM public.shipment_boxes sb JOIN public.boxes b ON b.id=sb.box_id
        WHERE sb.shipment_id=sid AND (
            NOT EXISTS (SELECT FROM public.shipment_cards sc WHERE sc.shipment_id=sid AND sc.box_id=sb.box_id)
            OR (sb.received_at IS NOT NULL AND (sh.handed_over_at IS NULL OR sb.received_at<sh.handed_over_at))
            OR (sh.handed_over_at IS NOT NULL AND
                (public.medarchive_rehearsal_effective_box_receipt(sid,b.id) IS NULL)
                    IS DISTINCT FROM (b.current_shipment_id IS NOT DISTINCT FROM sid))
            OR (public.medarchive_rehearsal_effective_box_receipt(sid,b.id) IS NULL AND EXISTS (
                SELECT FROM public.box_card_memberships m WHERE m.box_id=b.id AND m.removed_at IS NULL
                AND NOT EXISTS (SELECT FROM public.shipment_cards sc WHERE sc.shipment_id=sid
                                AND sc.box_id=b.id AND sc.card_id=m.card_id)))
            OR (public.medarchive_rehearsal_effective_box_receipt(sid,b.id) IS NOT NULL AND NOT EXISTS (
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
        CROSS JOIN LATERAL (SELECT public.medarchive_rehearsal_effective_box_receipt(sid,sc.box_id) IS NULL AS outstanding) x
        WHERE sc.shipment_id=sid AND (
            sb.box_id IS NULL OR sc.received_at IS DISTINCT FROM sb.received_at
            OR sc.received_by IS DISTINCT FROM sb.received_by
            OR (sh.request_id IS NULL)<>(sc.request_item_id IS NULL)
            OR (sh.request_id IS NOT NULL AND (i.request_id IS DISTINCT FROM sh.request_id
              OR i.card_id IS DISTINCT FROM c.id OR i.status IS DISTINCT FROM
                CASE WHEN sh.status='draft' THEN 'extracted' WHEN x.outstanding THEN 'issued_pending_receipt' ELSE 'completed' END))
            OR (x.outstanding AND NOT EXISTS (SELECT FROM public.box_card_memberships m
                WHERE m.box_id=sc.box_id AND m.card_id=sc.card_id AND m.removed_at IS NULL))
            OR (sh.handed_over_at IS NOT NULL AND x.outstanding IS DISTINCT FROM (c.current_shipment_id IS NOT DISTINCT FROM sid))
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
