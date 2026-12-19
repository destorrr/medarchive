DROP FUNCTION public.medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,jsonb,uuid,uuid)
-- next
DROP FUNCTION public.medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid,jsonb)
-- next
CREATE OR REPLACE FUNCTION public.medarchive_grouped_fulfill(p_actor uuid, p_action text, p_request uuid, p_ship uuid, p_courier uuid)
 RETURNS TABLE(result_code text, shipment_id uuid)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    r public.archive_requests%ROWTYPE;
    sh public.shipments%ROWTYPE;
    parent uuid;
    src uuid;
    label text;
    cards_sent uuid[];
    ts timestamptz;
    sid uuid;
BEGIN
    PERFORM id FROM public.users WHERE id=p_actor AND is_active AND role='archive' FOR UPDATE;
    IF NOT FOUND THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
    SELECT id INTO src FROM public.locations WHERE kind='archive' AND is_active FOR UPDATE;
    IF NOT FOUND THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
    IF p_action='create' THEN parent:=p_request;
    ELSE SELECT request_id INTO parent FROM public.shipments WHERE id=p_ship; END IF;
    SELECT * INTO r FROM public.archive_requests WHERE id=parent AND status='processing' FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (SELECT FROM public.locations WHERE id=r.requester_location_id AND is_active FOR UPDATE)
        THEN RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN; END IF;
    IF p_action<>'create' THEN
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship AND request_id=r.id AND NOT boxed FOR UPDATE;
        IF NOT FOUND OR sh.status<>'draft' OR sh.issued_by<>p_actor
            THEN RETURN QUERY SELECT 'author'::text,NULL::uuid; RETURN; END IF;

    ELSIF EXISTS (SELECT FROM public.shipments WHERE request_id=r.id) THEN
        RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN;
    END IF;
    SELECT full_name INTO label FROM public.couriers
        WHERE id=CASE WHEN p_action='handover' THEN sh.courier_id ELSE p_courier END AND is_active FOR UPDATE;
    IF NOT FOUND THEN RETURN QUERY SELECT 'courier'::text,NULL::uuid; RETURN; END IF;
    IF p_action='courier' THEN
        UPDATE public.shipments SET courier_id=p_courier WHERE id=p_ship;
        UPDATE public.grouped_fulfillment_courier_snapshot s SET courier_name=label WHERE s.shipment_id=p_ship;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('shipment.courier_changed','shipment',p_ship,p_actor,
                   jsonb_build_object('courier_id',p_courier,'courier_name',label,'previous_courier_id',sh.courier_id));
        RETURN QUERY SELECT 'ok'::text,p_ship; RETURN;
    END IF;

    PERFORM id FROM public.archive_request_items WHERE request_id=r.id ORDER BY card_id FOR UPDATE;
    SELECT array_agg(card_id ORDER BY card_id) INTO cards_sent FROM public.archive_request_items
        WHERE request_id=r.id AND status='extracted';
    IF cards_sent IS NULL THEN RETURN QUERY SELECT 'empty'::text,NULL::uuid; RETURN; END IF;
    IF EXISTS (SELECT FROM public.archive_request_items WHERE request_id=r.id AND
        (status NOT IN ('extracted','removed_by_archive','not_found','removed_by_central_office')
         OR (status='extracted' AND NOT reservation_active)))
        THEN RETURN QUERY SELECT 'processing'::text,NULL::uuid; RETURN; END IF;
    PERFORM id FROM public.cards WHERE id=ANY(cards_sent) ORDER BY id FOR UPDATE;
    IF EXISTS (SELECT FROM public.cards c WHERE c.id=ANY(cards_sent) AND (
        c.status<>'active' OR c.custody_status<>'available' OR c.current_location_id IS DISTINCT FROM src
        OR EXISTS (SELECT FROM public.locations l WHERE l.id=r.requester_location_id
                   AND l.kind='branch' AND l.branch_id IS DISTINCT FROM c.origin_branch_id)
        OR EXISTS (SELECT FROM public.box_card_memberships m WHERE m.card_id=c.id AND m.removed_at IS NULL)
        OR EXISTS (SELECT FROM public.card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
        OR EXISTS (SELECT FROM public.card_placements cp WHERE cp.card_id=c.id AND cp.removed_at IS NULL)
    )) THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;

    IF p_action='handover' THEN
        PERFORM public.medarchive_validate_issue(p_ship);
        SELECT courier_name INTO STRICT label FROM public.grouped_fulfillment_courier_snapshot s WHERE s.shipment_id=p_ship;
        ts:=clock_timestamp();
        UPDATE public.shipments SET status='in_transit',handed_over_at=ts WHERE id=p_ship;
        UPDATE public.archive_request_items SET status='issued_pending_receipt',updated_at=ts
            WHERE request_id=r.id AND status='extracted';
        UPDATE public.cards SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=ts WHERE id=ANY(cards_sent);
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('shipment.handed_over','shipment',p_ship,p_actor,jsonb_build_object(
                'courier_full_name',label,'courier_id',sh.courier_id,'request_id',r.id,
                'card_ids',cards_sent,'standalone_cards',cards_sent));
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            SELECT 'card.shipment_handed_over','card',card_id,p_actor,jsonb_build_object(
                'shipment_id',p_ship,'from_location_id',src,'to_location_id',r.requester_location_id)
            FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship;
        RETURN QUERY SELECT 'ok'::text,p_ship; RETURN;
    END IF;

    INSERT INTO public.shipments(from_location_id,to_location_id,courier_id,issued_by,request_id,boxed)
        VALUES(src,r.requester_location_id,p_courier,p_actor,r.id,false) RETURNING id INTO sid;
    INSERT INTO public.grouped_fulfillment_courier_snapshot(shipment_id,courier_name) VALUES(sid,label);
    INSERT INTO public.shipment_cards(shipment_id,card_id,request_item_id)
        SELECT sid,i.card_id,i.id FROM public.archive_request_items i
        WHERE i.request_id=r.id AND i.status='extracted';
    PERFORM public.medarchive_validate_issue(sid);
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES('shipment.draft_created','shipment',sid,p_actor,jsonb_build_object(
            'request_id',r.id,'courier_id',p_courier,'courier_name',label,
            'items',(SELECT jsonb_agg(jsonb_build_object('item_id',sc.request_item_id,'card_id',sc.card_id))
                     FROM public.shipment_cards sc WHERE sc.shipment_id=sid)));
    RETURN QUERY SELECT 'ok'::text,sid;
END $function$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_grouped_fulfill_command(p_actor uuid, p_action text, p_request uuid, p_ship uuid, p_courier uuid, p_command uuid, p_correlation uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        sid uuid;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('create','courier','handover') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'grouped_fulfill.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('request_id',p_request,'shipment_id',p_ship,'courier_id',p_courier)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.shipments s JOIN public.locations l ON l.id=s.from_location_id WHERE s.id=(prior.result_envelope->'result_payload'->>'shipment_id')::uuid AND s.request_id IS NOT NULL AND l.is_active AND l.kind=a.role) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.shipment_id INTO code,sid FROM public.medarchive_grouped_fulfill(p_actor,p_action,p_request,p_ship,p_courier) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('shipment_id',sid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $function$
