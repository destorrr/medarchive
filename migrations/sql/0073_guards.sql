CREATE OR REPLACE FUNCTION public.medarchive_rehearsal_route_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NEW.boxed <> (NEW.request_id IS NULL) OR (TG_OP='UPDATE' AND NEW.boxed<>OLD.boxed)
       OR NOT EXISTS (
        SELECT FROM public.locations src CROSS JOIN public.locations dst
        WHERE src.id=NEW.from_location_id AND dst.id=NEW.to_location_id AND (
            (NEW.boxed AND ((src.kind IN ('branch','central_office') AND dst.kind='archive')
                OR (src.kind='branch' AND dst.kind='central_office')))
            OR (NOT NEW.boxed AND src.kind='archive' AND dst.kind IN ('central_office','branch')
                AND NEW.status IN ('draft','in_transit','received','cancelled') AND EXISTS (
                SELECT FROM public.archive_requests r WHERE r.id=NEW.request_id AND r.requester_location_id=dst.id))
        )
    ) THEN RAISE EXCEPTION 'Invalid route or cargo type' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_guard_card_external_custody() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.cards c JOIN public.shipments s ON s.id=NEW.shipment_id
        WHERE c.id=NEW.card_id AND c.custody_status='available'
        AND s.boxed=(NEW.box_id IS NOT NULL) AND s.boxed=(NEW.request_item_id IS NULL)
    ) THEN RAISE EXCEPTION 'Invalid cargo, external or unlinked card' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
-- next
CREATE FUNCTION public.medarchive_issue_reopened(sid uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM public.domain_events e JOIN public.domain_events fix ON fix.correction_of_event_id=e.id
        WHERE e.aggregate_type='shipment' AND e.aggregate_id=sid AND e.event_type='shipment.received'
          AND fix.aggregate_type='shipment' AND fix.aggregate_id=sid AND fix.event_type='shipment.receipt_corrected'
          AND e.id=(SELECT max(id) FROM public.domain_events WHERE aggregate_type='shipment'
                    AND aggregate_id=sid AND event_type='shipment.received')
    )
$$;
-- next
CREATE FUNCTION public.medarchive_validate_issue(sid uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    sh public.shipments%ROWTYPE;
    expected integer;
    first_receipt record;
BEGIN
    SELECT * INTO sh FROM public.shipments WHERE id=sid FOR UPDATE;
    SELECT count(*) INTO expected FROM public.shipment_cards WHERE shipment_id=sid;
    SELECT occurred_at,actor_user_id INTO first_receipt FROM public.domain_events
        WHERE aggregate_type='shipment' AND aggregate_id=sid AND event_type='shipment.received' ORDER BY id LIMIT 1;
    IF sh.request_id IS NULL OR sh.boxed OR expected=0
       OR EXISTS (SELECT FROM public.shipment_boxes WHERE shipment_id=sid)
       OR EXISTS (
        SELECT FROM public.shipment_cards sc JOIN public.cards c ON c.id=sc.card_id
        LEFT JOIN public.archive_request_items i ON i.id=sc.request_item_id
        WHERE sc.shipment_id=sid AND (
            sc.box_id IS NOT NULL OR i.card_id IS DISTINCT FROM c.id OR i.request_id IS DISTINCT FROM sh.request_id
            OR sc.received_at IS DISTINCT FROM first_receipt.occurred_at
            OR sc.received_by IS DISTINCT FROM first_receipt.actor_user_id
            OR i.status IS DISTINCT FROM CASE sh.status WHEN 'draft' THEN 'extracted'
                WHEN 'in_transit' THEN 'issued_pending_receipt' WHEN 'received' THEN 'completed' ELSE 'cancelled' END
            OR (sh.status='in_transit') IS DISTINCT FROM (c.current_shipment_id IS NOT DISTINCT FROM sid)
            OR (sh.status='draft' AND c.current_location_id IS DISTINCT FROM sh.from_location_id)
            OR (sh.status IN ('draft','in_transit') AND
                (c.status<>'active' OR c.custody_status<>'available' OR NOT i.reservation_active
                 OR EXISTS (SELECT FROM public.box_card_memberships m WHERE m.card_id=c.id AND m.removed_at IS NULL)))
        )
    ) OR EXISTS (
        SELECT FROM public.archive_request_items i WHERE i.request_id=sh.request_id AND (
            i.status='pending' OR (i.status IN ('extracted','issued_pending_receipt','completed')
            AND NOT EXISTS (SELECT FROM public.shipment_cards sc WHERE sc.shipment_id=sid AND sc.request_item_id=i.id)))
    ) THEN RAISE EXCEPTION 'Incomplete or inconsistent archive issue' USING ERRCODE='23514'; END IF;
    IF (sh.status='received' AND NOT EXISTS (
        SELECT FROM public.domain_events e WHERE e.aggregate_type='shipment' AND e.aggregate_id=sid
          AND e.event_type='shipment.received' AND e.actor_user_id=sh.received_by AND e.occurred_at=sh.received_at
          AND e.occurred_at>=sh.handed_over_at AND (e.payload->>'actual')::integer=expected
          AND e.payload->'composition_mismatch'='false'::jsonb
          AND NOT EXISTS (SELECT FROM public.domain_events f WHERE f.correction_of_event_id=e.id)
    )) OR (sh.status<>'received' AND first_receipt.occurred_at IS NOT NULL AND NOT public.medarchive_issue_reopened(sid))
    THEN RAISE EXCEPTION 'Invalid archive receipt' USING ERRCODE='23514'; END IF;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_validate_target_manifest(p_shipment_id uuid) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF EXISTS (SELECT FROM public.shipments WHERE id=p_shipment_id AND boxed) THEN
        PERFORM public.medarchive_validate_cargo(p_shipment_id);
    ELSE
        PERFORM public.medarchive_validate_issue(p_shipment_id);
    END IF;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_validate_target_receipts(p_shipment_id uuid) RETURNS void
LANGUAGE sql SET search_path=pg_catalog,pg_temp AS $$
    SELECT public.medarchive_validate_target_manifest(p_shipment_id)
$$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_rehearsal_validate_ordinary() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE sid uuid;
BEGIN
    IF TG_TABLE_NAME='shipments' THEN sid:=NEW.id;
    ELSIF TG_TABLE_NAME IN ('shipment_boxes','shipment_cards') THEN
        sid:=CASE WHEN TG_OP='DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
    ELSE sid:=coalesce(NEW.current_shipment_id, OLD.current_shipment_id);
    END IF;
    IF sid IS NOT NULL THEN PERFORM public.medarchive_validate_target_manifest(sid); END IF;
    RETURN NULL;
END $$;
