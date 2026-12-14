CREATE FUNCTION public.medarchive_dispatch(p_actor uuid,p_ship uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    a public.users%ROWTYPE;
    sh public.shipments%ROWTYPE;
    src public.locations%ROWTYPE;
    dst public.locations%ROWTYPE;
    label text;
    boxes_sent uuid[];
    cards_sent uuid[];
    ts timestamptz;
BEGIN
    SELECT * INTO a FROM public.users WHERE id=p_actor AND is_active FOR UPDATE;
    IF NOT FOUND THEN RETURN 'actor'; END IF;
    SELECT * INTO sh FROM public.shipments WHERE id=p_ship AND boxed FOR UPDATE;
    IF NOT FOUND OR sh.status<>'draft' THEN RETURN 'draft'; END IF;
    IF sh.issued_by<>a.id THEN RETURN 'author'; END IF;
    PERFORM id FROM public.locations WHERE id IN (sh.from_location_id,sh.to_location_id) ORDER BY id FOR UPDATE;
    SELECT * INTO src FROM public.locations WHERE id=sh.from_location_id;
    SELECT * INTO dst FROM public.locations WHERE id=sh.to_location_id;
    IF NOT src.is_active OR NOT dst.is_active THEN RETURN 'location'; END IF;
    IF a.role<>src.kind OR a.branch_id IS DISTINCT FROM src.branch_id THEN RETURN 'scope'; END IF;
    IF sh.request_id IS NULL THEN
        SELECT full_name INTO label FROM public.couriers WHERE id=sh.courier_id FOR UPDATE;
    ELSE
        SELECT courier_name INTO label FROM public.grouped_fulfillment_courier_snapshot WHERE shipment_id=p_ship;
    END IF;
    IF label IS NULL THEN RETURN 'courier'; END IF;
    SELECT array_agg(box_id ORDER BY box_id) INTO boxes_sent FROM public.shipment_boxes WHERE shipment_id=p_ship;
    IF boxes_sent IS NULL THEN RETURN 'empty'; END IF;
    PERFORM id FROM public.boxes WHERE id=ANY(boxes_sent) ORDER BY id FOR UPDATE;
    IF EXISTS (SELECT FROM public.boxes b WHERE b.id=ANY(boxes_sent) AND (
        b.status<>'active' OR b.current_location_id IS DISTINCT FROM src.id
        OR (src.kind='branch' AND dst.kind='archive' AND b.packing_mode<>'initial')
        OR EXISTS (SELECT FROM public.box_placements WHERE box_id=b.id AND removed_at IS NULL)
        OR NOT EXISTS (SELECT FROM public.box_card_memberships WHERE box_id=b.id AND removed_at IS NULL)
    )) THEN RETURN 'box'; END IF;
    PERFORM card_id FROM public.box_card_memberships WHERE box_id=ANY(boxes_sent) AND removed_at IS NULL
        ORDER BY card_id FOR UPDATE;
    SELECT array_agg(card_id ORDER BY card_id) INTO cards_sent FROM public.box_card_memberships
        WHERE box_id=ANY(boxes_sent) AND removed_at IS NULL;
    PERFORM id FROM public.cards WHERE id=ANY(cards_sent) ORDER BY id FOR UPDATE;
    IF EXISTS (SELECT FROM public.cards c WHERE c.id=ANY(cards_sent) AND (
        c.status<>'active' OR c.custody_status<>'available' OR c.current_location_id IS DISTINCT FROM src.id
        OR (src.kind='branch' AND c.origin_branch_id<>src.branch_id)
        OR EXISTS (SELECT FROM public.archive_request_items i WHERE i.card_id=c.id AND i.reservation_active
                   AND i.request_id IS DISTINCT FROM sh.request_id)
        OR EXISTS (SELECT FROM public.card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
        OR EXISTS (SELECT FROM public.card_placements cp WHERE cp.card_id=c.id AND cp.removed_at IS NULL)
    )) THEN RETURN 'card'; END IF;

    IF sh.request_id IS NULL THEN
        INSERT INTO public.shipment_cards(shipment_id,box_id,card_id)
            SELECT p_ship,box_id,card_id FROM public.box_card_memberships
            WHERE box_id=ANY(boxes_sent) AND removed_at IS NULL;
    END IF;
    PERFORM public.medarchive_validate_cargo(p_ship);
    ts:=clock_timestamp();
    UPDATE public.shipments SET status='in_transit',handed_over_at=ts WHERE id=p_ship;
    UPDATE public.archive_request_items SET status='issued_pending_receipt',updated_at=ts
        WHERE request_id=sh.request_id AND status='extracted';
    UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=ts WHERE id=ANY(boxes_sent);
    UPDATE public.cards SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=ts WHERE id=ANY(cards_sent);
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES('shipment.handed_over','shipment',p_ship,a.id,jsonb_build_object(
            'courier_full_name',label,'courier_id',sh.courier_id,'boxes',boxes_sent,'request_id',sh.request_id,
            'boxed_cards',cards_sent,'card_ids',cards_sent,'standalone_cards','[]'::jsonb));
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        SELECT 'box.shipment_handed_over','box',box_id,a.id,jsonb_build_object(
            'shipment_id',p_ship,'from_location_id',src.id,'to_location_id',dst.id)
        FROM public.shipment_boxes WHERE shipment_id=p_ship;
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        SELECT 'card.shipment_handed_over','card',card_id,a.id,jsonb_build_object(
            'shipment_id',p_ship,'box_id',box_id,'from_location_id',src.id,'to_location_id',dst.id)
        FROM public.shipment_cards WHERE shipment_id=p_ship;
    RETURN 'ok';
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_shipment_transport(p_actor uuid,p_action text,p_ship uuid,p_box uuid)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
    IF p_action IS DISTINCT FROM 'handover' OR NOT EXISTS (
        SELECT FROM public.shipments WHERE id=p_ship AND request_id IS NULL AND boxed
    ) THEN RETURN 'action'; END IF;
    RETURN public.medarchive_dispatch(p_actor,p_ship);
END $$;
-- next
DROP FUNCTION public.medarchive_grouped_fulfill_command(uuid,text,uuid,uuid,uuid,uuid[],uuid,uuid)
-- next
DROP FUNCTION public.medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid,uuid[])
-- next
CREATE FUNCTION public.medarchive_grouped_fulfill(
    p_actor uuid,p_action text,p_request uuid,p_ship uuid,p_courier uuid,p_items jsonb
) RETURNS TABLE(result_code text,shipment_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    r public.archive_requests%ROWTYPE;
    sh public.shipments%ROWTYPE;
    parent uuid;
    src uuid;
    label text;
    bid uuid;
    it record;
    rc text;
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
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship AND request_id=r.id AND boxed FOR UPDATE;
        IF NOT FOUND OR sh.status<>'draft' OR sh.issued_by<>p_actor
            THEN RETURN QUERY SELECT 'author'::text,NULL::uuid; RETURN; END IF;
        IF p_action='handover' THEN
            RETURN QUERY SELECT public.medarchive_dispatch(p_actor,p_ship),p_ship; RETURN;
        END IF;
    END IF;
    SELECT full_name INTO label FROM public.couriers WHERE id=p_courier AND is_active FOR UPDATE;
    IF NOT FOUND THEN RETURN QUERY SELECT 'courier'::text,NULL::uuid; RETURN; END IF;
    IF p_action='courier' THEN
        UPDATE public.shipments SET courier_id=p_courier WHERE id=p_ship;
        UPDATE public.grouped_fulfillment_courier_snapshot s SET courier_name=label WHERE s.shipment_id=p_ship;
        RETURN QUERY SELECT 'ok'::text,p_ship; RETURN;
    END IF;
    IF p_action IS DISTINCT FROM 'create' OR EXISTS (SELECT FROM public.shipments WHERE request_id=r.id)
        THEN RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN; END IF;
    PERFORM id FROM public.archive_request_items WHERE request_id=r.id ORDER BY card_id FOR UPDATE;
    IF jsonb_typeof(p_items) IS DISTINCT FROM 'object' OR p_items='{}'::jsonb
        THEN RETURN QUERY SELECT 'empty'::text,NULL::uuid; RETURN; END IF;
    IF EXISTS (SELECT FROM public.archive_request_items i WHERE i.request_id=r.id AND
        (i.status NOT IN ('extracted','removed_by_archive','not_found','removed_by_central_office')
         OR (i.status='extracted' AND (NOT i.reservation_active OR p_items->>i.id::text IS NULL))))
        OR (SELECT count(*) FROM jsonb_object_keys(p_items)) <>
           (SELECT count(*) FROM public.archive_request_items WHERE request_id=r.id AND status='extracted')
        THEN RETURN QUERY SELECT 'processing'::text,NULL::uuid; RETURN; END IF;
    FOR bid IN SELECT DISTINCT value::uuid FROM jsonb_each_text(p_items) ORDER BY 1 LOOP
        PERFORM id FROM public.boxes WHERE id=bid AND status='active' AND packing_mode='mixed'
            AND current_location_id=src FOR UPDATE;
        IF NOT FOUND OR EXISTS (SELECT FROM public.box_card_memberships WHERE box_id=bid AND removed_at IS NULL)
            OR EXISTS (SELECT FROM public.box_placements WHERE box_id=bid AND removed_at IS NULL)
            THEN RETURN QUERY SELECT 'box'::text,NULL::uuid; RETURN; END IF;
    END LOOP;
    BEGIN
        FOR it IN SELECT i.id,i.card_id FROM public.archive_request_items i
                  WHERE i.request_id=r.id AND i.status='extracted' ORDER BY i.card_id LOOP
            bid:=(p_items->>it.id::text)::uuid;
            SELECT p.result_code INTO rc FROM public.medarchive_grouped_pack(p_actor,NULL,bid,ARRAY[it.card_id],'add',false,r.id) p;
            IF rc IS DISTINCT FROM 'ok' THEN RAISE EXCEPTION USING ERRCODE='P6901'; END IF;
        END LOOP;
    EXCEPTION WHEN SQLSTATE 'P6901' THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN;
    END;
    INSERT INTO public.shipments(from_location_id,to_location_id,courier_id,issued_by,request_id)
        VALUES(src,r.requester_location_id,p_courier,p_actor,r.id) RETURNING id INTO sid;
    INSERT INTO public.grouped_fulfillment_courier_snapshot(shipment_id,courier_name) VALUES(sid,label);
    INSERT INTO public.shipment_boxes(shipment_id,box_id) SELECT DISTINCT sid,value::uuid FROM jsonb_each_text(p_items);
    INSERT INTO public.shipment_cards(shipment_id,box_id,card_id,request_item_id)
        SELECT sid,(p_items->>i.id::text)::uuid,i.card_id,i.id FROM public.archive_request_items i
        WHERE i.request_id=r.id AND i.status='extracted';
    PERFORM public.medarchive_validate_cargo(sid);
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES('shipment.draft_created','shipment',sid,p_actor,jsonb_build_object(
            'request_id',r.id,'courier_id',p_courier,'courier_name',label,'boxes_by_item',p_items,
            'items',(SELECT jsonb_agg(jsonb_build_object('item_id',sc.request_item_id,'card_id',sc.card_id))
                     FROM public.shipment_cards sc WHERE sc.shipment_id=sid)));
    RETURN QUERY SELECT 'ok'::text,sid;
END $$;
-- next
CREATE OR REPLACE FUNCTION public.medarchive_grouped_fulfill_command(p_actor uuid, p_action text, p_request uuid, p_ship uuid, p_courier uuid, p_items jsonb, p_command uuid, p_correlation uuid)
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
        fingerprint := encode(sha256(convert_to(jsonb_build_object('request_id',p_request,'shipment_id',p_ship,'courier_id',p_courier,'items',p_items)::text,'UTF8')),'hex');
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
            SELECT d.result_code,d.shipment_id INTO code,sid FROM public.medarchive_grouped_fulfill(p_actor,p_action,p_request,p_ship,p_courier,p_items) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('shipment_id',sid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $function$;
