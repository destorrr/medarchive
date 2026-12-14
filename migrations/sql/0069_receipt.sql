CREATE FUNCTION public.medarchive_finish_delivery(sid uuid,actor uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    sh public.shipments%ROWTYPE;
    pending integer;
    total integer;
BEGIN
    SELECT * INTO sh FROM public.shipments WHERE id=sid FOR UPDATE;
    IF sh.status='received' THEN RETURN; END IF;
    SELECT count(*),count(*) FILTER (WHERE public.medarchive_rehearsal_effective_box_receipt(sid,box_id) IS NULL)
        INTO total,pending FROM public.shipment_boxes WHERE shipment_id=sid;
    IF pending>0 OR EXISTS (SELECT FROM public.shipment_discrepancies d WHERE d.shipment_id=sid
          AND NOT EXISTS (SELECT FROM public.domain_events e WHERE e.aggregate_id=sid
            AND e.event_type='shipment.discrepancy_resolved' AND e.payload->>'discrepancy_id'=d.id::text))
    THEN
        UPDATE public.shipments SET status=CASE WHEN request_id IS NOT NULL AND pending BETWEEN 1 AND total-1
            THEN 'partially_received' ELSE 'in_transit' END WHERE id=sid;
        RETURN;
    END IF;
    UPDATE public.shipments SET status='received',received_by=actor,received_at=clock_timestamp() WHERE id=sid;
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES('shipment.received','shipment',sid,actor,jsonb_build_object('to_location_id',sh.to_location_id,'request_id',sh.request_id));
    IF sh.request_id IS NOT NULL THEN
        UPDATE public.archive_requests SET status='completed',updated_at=clock_timestamp() WHERE id=sh.request_id;
        UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
            WHERE request_id=sh.request_id AND reservation_active;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('archive_request.completed','archive_request',sh.request_id,actor,jsonb_build_object('shipment_id',sid));
    END IF;
END $$;
-- next
CREATE FUNCTION public.medarchive_receive_box_command(
    p_actor uuid,p_ship uuid,p_box uuid,p_actual integer,p_mismatch boolean,p_command uuid,p_correlation uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    sh public.shipments%ROWTYPE;
    m public.shipment_boxes%ROWTYPE;
    prior public.command_ledger%ROWTYPE;
    fingerprint text;
    expected integer;
    accepted boolean;
    ts timestamptz;
    outcome jsonb;
    payload jsonb;
    rejection jsonb:=jsonb_build_object('result_version',1,'command_id',p_command,'correlation_id',p_correlation,
        'completed_at',clock_timestamp(),'result_payload','{}'::jsonb);
BEGIN
    IF p_command IS NULL OR p_correlation IS NULL OR p_actual IS NULL OR p_actual<0 OR p_mismatch IS NULL
        THEN RETURN rejection || jsonb_build_object('result_code','invalid'); END IF;
    fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_ship,p_box,p_actual,p_mismatch)::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
    PERFORM id FROM public.users WHERE id=p_actor AND is_active FOR UPDATE;
    IF NOT FOUND THEN RETURN rejection || jsonb_build_object('result_code','scope'); END IF;
    SELECT * INTO sh FROM public.shipments WHERE id=p_ship AND boxed FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.locations l JOIN public.users a ON a.id=p_actor AND l.kind=a.role
        WHERE l.id=sh.to_location_id AND l.is_active AND l.branch_id IS NOT DISTINCT FROM a.branch_id FOR UPDATE OF l
    ) THEN RETURN rejection || jsonb_build_object('result_code','scope'); END IF;
    SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
    IF FOUND THEN
        IF prior.actor_user_id<>p_actor OR prior.command_type<>'shipment.count' OR prior.input_hash<>fingerprint
            THEN RETURN rejection || jsonb_build_object('result_code','idempotency_key_reused'); END IF;
        RETURN prior.result_envelope;
    END IF;
    SELECT * INTO m FROM public.shipment_boxes WHERE shipment_id=p_ship AND box_id=p_box FOR UPDATE;
    IF NOT FOUND OR sh.status NOT IN ('in_transit','partially_received')
       OR public.medarchive_rehearsal_effective_box_receipt(p_ship,p_box) IS NOT NULL
       THEN RETURN rejection || jsonb_build_object('result_code','receipt'); END IF;
    IF EXISTS (SELECT FROM public.shipment_discrepancies d WHERE d.shipment_id=p_ship
        AND d.kind='missing_box' AND d.expected_box_id=p_box AND NOT EXISTS (
            SELECT FROM public.domain_events e WHERE e.aggregate_id=p_ship AND e.event_type='shipment.discrepancy_resolved'
            AND e.payload->>'discrepancy_id'=d.id::text))
        THEN RETURN rejection || jsonb_build_object('result_code','missing'); END IF;
    PERFORM id FROM public.boxes WHERE id=p_box AND current_shipment_id=p_ship FOR UPDATE;
    IF NOT FOUND THEN RETURN rejection || jsonb_build_object('result_code','box'); END IF;
    PERFORM c.id FROM public.cards c JOIN public.shipment_cards sc ON sc.card_id=c.id
        WHERE sc.shipment_id=p_ship AND sc.box_id=p_box ORDER BY c.id FOR UPDATE OF c;
    PERFORM public.medarchive_validate_cargo(p_ship);
    SELECT count(*) INTO expected FROM public.shipment_cards WHERE shipment_id=p_ship AND box_id=p_box;
    accepted:=expected=p_actual AND NOT p_mismatch;
    ts:=clock_timestamp();
    payload:=jsonb_build_object('version',1,'shipment_id',p_ship,'box_id',p_box,'command_id',p_command,
        'expected',expected,'actual',p_actual,'composition_mismatch',p_mismatch,'accepted',accepted);
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
        VALUES('shipment.box_counted','shipment',p_ship,p_actor,ts,payload);
    IF accepted THEN
        IF m.received_at IS NULL THEN
            UPDATE public.shipment_boxes SET received_at=ts,received_by=p_actor WHERE shipment_id=p_ship AND box_id=p_box;
            UPDATE public.shipment_cards SET received_at=ts,received_by=p_actor WHERE shipment_id=p_ship AND box_id=p_box;
        END IF;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            VALUES('shipment.box_received','shipment',p_ship,p_actor,ts,payload),
                  ('box.shipment_received','box',p_box,p_actor,ts,payload||jsonb_build_object('to_location_id',sh.to_location_id));
        UPDATE public.boxes SET current_location_id=sh.to_location_id,current_shipment_id=NULL,updated_at=ts WHERE id=p_box;
        UPDATE public.cards c SET current_location_id=sh.to_location_id,current_shipment_id=NULL,updated_at=ts
            FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND sc.card_id=c.id;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            SELECT 'card.shipment_received','card',card_id,p_actor,payload||jsonb_build_object('to_location_id',sh.to_location_id)
            FROM public.shipment_cards WHERE shipment_id=p_ship AND box_id=p_box;
        IF sh.request_id IS NOT NULL THEN
            UPDATE public.archive_request_items i SET status='completed',resolved_at=ts,resolved_by=p_actor,updated_at=ts
                FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND sc.request_item_id=i.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                SELECT 'archive_request.item_received','archive_request',sh.request_id,p_actor,
                    payload||jsonb_build_object('item_id',request_item_id,'card_id',card_id)
                FROM public.shipment_cards WHERE shipment_id=p_ship AND box_id=p_box;
        END IF;
        PERFORM public.medarchive_finish_delivery(p_ship,p_actor);
    END IF;
    -- A mismatch is a committed attempt, including for idempotent retries.
    outcome:=jsonb_build_object('result_code','success','result_version',1,'command_id',p_command,
        'correlation_id',p_correlation,'completed_at',clock_timestamp(),'result_payload',payload);
    INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'shipment.count',fingerprint,outcome,clock_timestamp());
    RETURN outcome;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_shipment_discrepancy(p_actor uuid, p_action text, p_ship uuid, p_box uuid, p_discrepancy uuid, p_reason text, p_event bigint)
 RETURNS text
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    DECLARE
        a public.users%ROWTYPE;
        sh public.shipments%ROWTYPE;
        src public.locations%ROWTYPE;
        dst public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        m public.shipment_boxes%ROWTYPE;
        d public.shipment_discrepancies%ROWTYPE;
        e public.domain_events%ROWTYPE;
        correction_id bigint;
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('record','resolve','correct') THEN RETURN 'action'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN 'scope'; END IF;
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship FOR UPDATE;
        IF NOT FOUND OR NOT sh.boxed OR sh.status NOT IN ('in_transit','partially_received','received')
            OR (p_action='record' AND sh.status='received') THEN RETURN 'shipment'; END IF;
        PERFORM 1 FROM public.locations WHERE id IN (sh.from_location_id,sh.to_location_id) ORDER BY id FOR UPDATE;
        SELECT * INTO src FROM public.locations WHERE id=sh.from_location_id;
        SELECT * INTO dst FROM public.locations WHERE id=sh.to_location_id;
        IF NOT src.is_active OR NOT dst.is_active OR dst.kind<>a.role OR a.branch_id IS DISTINCT FROM dst.branch_id
            THEN RETURN 'route'; END IF;
        IF p_action='resolve' THEN
            SELECT * INTO d FROM public.shipment_discrepancies WHERE id=p_discrepancy AND shipment_id=sh.id FOR UPDATE;
            IF NOT FOUND THEN RETURN 'discrepancy'; END IF;

            IF NOT EXISTS (SELECT 1 FROM public.domain_events WHERE aggregate_id=sh.id
                AND event_type='shipment.discrepancy_resolved' AND payload->>'discrepancy_id'=d.id::text)
            THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.discrepancy_resolved','shipment',sh.id,a.id,jsonb_build_object('discrepancy_id',d.id));
            END IF;
            PERFORM public.medarchive_finish_delivery(sh.id,a.id);
            RETURN 'ok';
        END IF;
        SELECT * INTO m FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box FOR UPDATE;
        IF p_action='record' THEN
            IF p_reason='missing_box' THEN
                IF m.box_id IS NULL OR public.medarchive_rehearsal_effective_box_receipt(sh.id,p_box) IS NOT NULL THEN RETURN 'missing'; END IF;
                INSERT INTO public.shipment_discrepancies(shipment_id,kind,expected_box_id,recorded_by)
                VALUES(sh.id,p_reason,p_box,a.id);
            ELSIF p_reason='extra_box' THEN
                IF m.box_id IS NOT NULL OR p_box IS NULL OR NOT EXISTS(SELECT 1 FROM public.boxes WHERE id=p_box)
                    THEN RETURN 'extra'; END IF;
                INSERT INTO public.shipment_discrepancies(shipment_id,kind,observed_box_id,recorded_by)
                VALUES(sh.id,p_reason,p_box,a.id);
            ELSE RETURN 'reason';
            END IF;
            RETURN 'ok';
        END IF;
        SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
        IF NOT FOUND OR m.box_id IS NULL OR m.received_at IS NULL THEN RETURN 'receipt'; END IF;
        SELECT * INTO e FROM public.domain_events WHERE aggregate_type='shipment' AND aggregate_id=sh.id
            AND event_type IN ('shipment.box_received','shipment.box_receipt_corrected')
            AND payload->>'box_id'=p_box::text ORDER BY id DESC LIMIT 1;
        IF p_action='correct' THEN
            IF p_reason IS NULL OR p_reason NOT IN ('wrong_box','erroneous_confirmation') THEN RETURN 'reason'; END IF;
            IF e.id IS NULL OR e.id IS DISTINCT FROM p_event OR e.event_type<>'shipment.box_received'
                OR e.correction_of_event_id IS NOT NULL OR e.actor_user_id IS NULL OR e.occurred_at IS NULL
                OR e.payload->'version' IS DISTINCT FROM '1'::jsonb
                OR e.payload->>'shipment_id' IS DISTINCT FROM sh.id::text
                OR EXISTS (SELECT 1 FROM public.domain_events WHERE correction_of_event_id=p_event
                    AND event_type='shipment.box_receipt_corrected') THEN RETURN 'original'; END IF;
            -- Compensation cannot rewind a subsequent move, repack, placement or reservation.
            PERFORM c.id FROM public.cards c JOIN public.shipment_cards sc ON sc.card_id=c.id
                WHERE sc.shipment_id=p_ship AND sc.box_id=p_box ORDER BY c.id FOR UPDATE OF c;
            IF b.status<>'active' OR b.current_location_id IS DISTINCT FROM dst.id
                OR EXISTS (SELECT FROM public.box_placements WHERE box_id=p_box AND removed_at IS NULL)
                OR EXISTS (SELECT FROM public.shipment_boxes sb JOIN public.shipments s ON s.id=sb.shipment_id
                   WHERE sb.box_id=p_box AND s.id<>p_ship AND (s.status='draft' OR s.handed_over_at>sh.handed_over_at))
                OR EXISTS (SELECT FROM public.box_card_memberships bm WHERE bm.box_id=p_box
                           AND (bm.added_at>e.occurred_at OR bm.removed_at>e.occurred_at))
                OR EXISTS (SELECT FROM public.shipment_cards sc JOIN public.cards k ON k.id=sc.card_id
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND (k.current_location_id IS DISTINCT FROM dst.id
                      OR k.status<>'active' OR k.custody_status<>'available'
                      OR NOT EXISTS (SELECT FROM public.box_card_memberships mm
                          WHERE mm.box_id=p_box AND mm.card_id=k.id AND mm.removed_at IS NULL)
                      OR EXISTS (SELECT FROM public.card_writeoff_requests w WHERE w.card_id=k.id AND w.status IN ('submitted','processing'))))
                OR EXISTS (SELECT FROM public.archive_request_items i JOIN public.archive_request_items j ON j.card_id=i.card_id
                    WHERE i.request_id=sh.request_id AND i.status<>'removed_by_central_office'
                    AND j.request_id<>i.request_id AND j.reservation_active)
                OR EXISTS (SELECT FROM public.shipment_cards sc JOIN public.archive_request_items i ON i.card_id=sc.card_id
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND i.reservation_active
                      AND i.request_id IS DISTINCT FROM sh.request_id)
                THEN RETURN 'box'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,correction_of_event_id,occurred_at,payload)
            VALUES('shipment.box_receipt_corrected','shipment',sh.id,a.id,p_event,clock_timestamp(),
                jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',p_box,'original_event_id',p_event,'reason_code',p_reason)) RETURNING id INTO correction_id;
            INSERT INTO public.box_receipt_invalidations(receipt_event_id,correction_event_id,shipment_id,box_id,invalidated_by)
            VALUES(p_event,correction_id,sh.id,p_box,a.id);
            IF sh.status='received' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                VALUES('shipment.reopened','shipment',sh.id,a.id,clock_timestamp(),
                    jsonb_build_object('previous_received_by',sh.received_by,'previous_received_at',sh.received_at,
                        'correction_event_id',correction_id));
            END IF;
            UPDATE public.shipments SET status=CASE WHEN request_id IS NOT NULL AND EXISTS (
                SELECT FROM public.shipment_boxes sb WHERE sb.shipment_id=p_ship
                  AND public.medarchive_rehearsal_effective_box_receipt(p_ship,sb.box_id) IS NOT NULL)
                THEN 'partially_received' ELSE 'in_transit' END,received_by=NULL,received_at=NULL WHERE id=p_ship;
            UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=clock_timestamp() WHERE id=p_box;
            UPDATE public.cards k SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=clock_timestamp()
                FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND sc.card_id=k.id;
            IF sh.request_id IS NOT NULL THEN
                UPDATE public.archive_requests SET status='processing',updated_at=clock_timestamp() WHERE id=sh.request_id;
                UPDATE public.archive_request_items SET reservation_active=true
                    WHERE request_id=sh.request_id AND status<>'removed_by_central_office';
                UPDATE public.archive_request_items i SET status='issued_pending_receipt',resolved_at=NULL,resolved_by=NULL,
                    updated_at=clock_timestamp() FROM public.shipment_cards sc
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND sc.request_item_id=i.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('archive_request.receipt_corrected','archive_request',sh.request_id,a.id,
                        jsonb_build_object('shipment_id',p_ship,'box_id',p_box,'correction_event_id',correction_id));
            END IF;
        END IF;
        RETURN 'ok';
    END $function$;
