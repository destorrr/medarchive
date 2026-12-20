CREATE OR REPLACE FUNCTION public.medarchive_grouped_process(
    p_actor uuid, p_action text, p_request uuid, p_item uuid, p_box uuid, p_comment text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    r public.archive_requests%ROWTYPE;
    i public.archive_request_items%ROWTYPE;
    m public.box_card_memberships%ROWTYPE;
    placement record;
    rc text;
    target uuid;
    note text := btrim(coalesce(p_comment,''));
    payload jsonb;
BEGIN
    PERFORM id FROM public.users WHERE id=p_actor AND is_active AND role='archive' FOR UPDATE;
    IF NOT FOUND THEN RETURN 'scope'; END IF;
    SELECT * INTO r FROM public.archive_requests WHERE id=p_request FOR UPDATE;
    IF NOT FOUND THEN RETURN 'request'; END IF;
    IF p_action='start' THEN
        IF r.status<>'submitted' THEN RETURN 'request'; END IF;
        IF NOT EXISTS (SELECT FROM public.archive_request_items WHERE request_id=r.id AND status='pending')
            THEN RETURN 'empty'; END IF;
        UPDATE public.archive_requests SET status='processing',updated_at=clock_timestamp() WHERE id=r.id;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('archive_request.processing_started','archive_request',r.id,p_actor,'{}');
        RETURN 'ok';
    END IF;
    IF p_action='locate' THEN
        IF r.status NOT IN ('completed','cancelled') OR p_box IS NULL THEN RETURN 'request'; END IF;
    ELSIF r.status<>'processing' OR EXISTS (
        SELECT FROM public.shipments WHERE request_id=r.id AND status<>'cancelled'
    ) THEN RETURN 'request'; END IF;

    IF p_action<>'complete_empty' THEN
        SELECT * INTO i FROM public.archive_request_items
            WHERE request_id=r.id AND id=p_item AND reservation_active FOR UPDATE;
        IF NOT FOUND OR NOT (CASE p_action
            WHEN 'found' THEN i.status='pending'
            WHEN 'restore' THEN i.status IN ('not_found','removed_by_archive')
            WHEN 'locate' THEN i.status='not_found'
            WHEN 'remove' THEN i.status IN ('pending','extracted')
            WHEN 'not_found' THEN i.status IN ('pending','extracted')
            ELSE false END) THEN RETURN 'item'; END IF;
        SELECT * INTO m FROM public.box_card_memberships WHERE card_id=i.card_id AND removed_at IS NULL;
        SELECT box_id INTO target FROM public.box_card_memberships WHERE id=i.source_membership_id;
        PERFORM id FROM public.boxes WHERE id IN (m.box_id,p_box,target) ORDER BY id FOR UPDATE;
        PERFORM c.id FROM public.cards c JOIN public.locations l ON l.id=c.current_location_id
            WHERE c.id=i.card_id AND c.status='active' AND c.custody_status='available'
            AND c.current_shipment_id IS NULL AND l.kind='archive' AND l.is_active
            AND NOT EXISTS (SELECT FROM public.card_writeoff_requests w WHERE w.card_id=c.id
                            AND w.status IN ('submitted','processing')) FOR UPDATE OF c;
        IF NOT FOUND THEN RETURN 'card'; END IF;
        payload:=jsonb_build_object('item_id',i.id,'card_id',i.card_id,'previous_status',i.status,
                                    'source_membership_id',m.id,'source_box_id',m.box_id);

        IF p_action='locate' THEN
            IF NOT EXISTS (SELECT FROM public.boxes b JOIN public.locations l ON l.id=b.current_location_id
                WHERE b.id=p_box AND b.status='active' AND b.current_shipment_id IS NULL
                AND l.kind='archive' AND l.is_active)
            THEN RETURN 'membership'; END IF;
            -- Release the exceptional hold inside this transaction only. If the
            -- physical box differs, both membership changes must succeed.
            UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                WHERE id=i.id;
            IF m.box_id IS DISTINCT FROM p_box THEN
                IF m.id IS NOT NULL THEN
                    SELECT result_code INTO rc FROM public.medarchive_pack(
                        p_actor,NULL,m.box_id,ARRAY[i.card_id],'remove',true);
                    IF rc<>'ok' THEN RAISE EXCEPTION 'Cannot release old membership: %',rc; END IF;
                END IF;
                SELECT result_code INTO rc FROM public.medarchive_pack(p_actor,NULL,p_box,ARRAY[i.card_id],'add',false);
                IF rc<>'ok' THEN RAISE EXCEPTION 'Cannot confirm storage: %',rc; END IF;
            END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('archive_request.card_located','archive_request',r.id,p_actor,payload||jsonb_build_object('box_id',p_box)),
                  ('card.located','card',i.card_id,p_actor,payload||jsonb_build_object('request_id',r.id,'box_id',p_box));
            RETURN 'ok';
        END IF;

        IF p_action IN ('found','restore') THEN
            IF p_box IS NOT NULL AND p_box IS DISTINCT FROM m.box_id THEN RETURN 'membership'; END IF;
            IF m.id IS NOT NULL THEN
                SELECT result_code INTO rc FROM public.medarchive_grouped_pack(
                    p_actor,NULL,m.box_id,ARRAY[i.card_id],'remove',true,r.id);
                IF rc<>'ok' THEN RAISE EXCEPTION 'Cannot extract card: %',rc; END IF;
                IF NOT EXISTS (SELECT FROM public.box_card_memberships WHERE box_id=m.box_id AND removed_at IS NULL) THEN
                    UPDATE public.box_placements SET removed_at=clock_timestamp(),removed_by=p_actor
                        WHERE box_id=m.box_id AND removed_at IS NULL RETURNING id,shelf_id INTO placement;
                    IF FOUND THEN
                        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('box.removed_from_archive_shelf','box',m.box_id,p_actor,
                               jsonb_build_object('shelf_id',placement.shelf_id,'placement_id',placement.id));
                    END IF;
                END IF;
            END IF;
            UPDATE public.archive_request_items SET status='extracted',extracted_at=clock_timestamp(),extracted_by=p_actor,
                source_membership_id=m.id,returned_membership_id=NULL,resolved_at=NULL,resolved_by=NULL,
                updated_at=clock_timestamp() WHERE id=i.id;
            IF i.extracted_at IS NULL THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_extracted','archive_request',r.id,p_actor,payload);
            END IF;
            IF p_action='restore' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_result_corrected','archive_request',r.id,p_actor,
                       payload||jsonb_build_object('new_status','extracted','membership_id',m.id));
            END IF;
            RETURN 'ok';
        END IF;

        IF p_action='remove' THEN
            IF note !~ '[^[:space:]]' AND NOT EXISTS (SELECT FROM public.domain_events e WHERE e.aggregate_id=r.id
                AND e.event_type='archive_request.item_removed_by_archive' AND e.payload->>'item_id'=i.id::text)
                THEN RETURN 'comment'; END IF;
            IF i.status='pending' AND p_box IS NOT NULL AND p_box IS DISTINCT FROM m.box_id THEN RETURN 'membership'; END IF;
            IF i.status='extracted' THEN
                target:=coalesce(p_box,target);
                IF target IS NULL THEN RETURN 'membership'; END IF;
            END IF;
        END IF;
        -- A pending exception leaves the current storage untouched. Undo a
        -- mistaken positive result using the last extraction's own source.
        IF i.status='extracted' AND target IS NOT NULL THEN
            SELECT result_code INTO rc FROM public.medarchive_grouped_pack(
                p_actor,NULL,target,ARRAY[i.card_id],'add',false,r.id);
            IF rc<>'ok' THEN RAISE EXCEPTION 'Cannot restore membership: %',rc; END IF;
            SELECT * INTO STRICT m FROM public.box_card_memberships WHERE card_id=i.card_id AND removed_at IS NULL;
        END IF;
        UPDATE public.archive_request_items SET
            status=CASE WHEN p_action='remove' THEN 'removed_by_archive' ELSE 'not_found' END,
            resolved_at=clock_timestamp(),resolved_by=p_actor,returned_membership_id=m.id,updated_at=clock_timestamp()
            WHERE id=i.id;
        payload:=payload||jsonb_build_object('box_id',m.box_id,'membership_id',m.id);
        IF note<>'' THEN payload:=payload||jsonb_build_object('comment',note); END IF;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES(CASE WHEN p_action='remove' THEN 'archive_request.item_removed_by_archive'
                    ELSE 'archive_request.item_marked_not_found' END,'archive_request',r.id,p_actor,payload);
    END IF;
    IF NOT EXISTS (SELECT FROM public.archive_request_items WHERE request_id=r.id
                   AND status NOT IN ('not_found','removed_by_archive','removed_by_central_office')) THEN
        UPDATE public.archive_requests SET status='completed',updated_at=clock_timestamp() WHERE id=r.id;
        UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
            WHERE request_id=r.id AND reservation_active AND status<>'not_found';
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        VALUES('archive_request.completed','archive_request',r.id,p_actor,jsonb_build_object('without_shipment',true));
    ELSIF p_action='complete_empty' THEN RETURN 'item'; END IF;
    RETURN 'ok';
END $$;
-- next
CREATE FUNCTION public.medarchive_grouped_found_command(
    p_actor uuid, p_request uuid, p_items uuid[], p_command uuid, p_correlation uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    prior public.command_ledger%ROWTYPE;
    fingerprint text;
    ts timestamptz;
    outcome jsonb;
    item uuid;
    rc text;
    rejection jsonb:=jsonb_build_object('result_version',1,'command_id',p_command,'correlation_id',p_correlation,
        'completed_at',clock_timestamp(),'result_payload','{}'::jsonb);
BEGIN
    IF p_actor IS NULL OR p_request IS NULL OR p_command IS NULL OR p_correlation IS NULL
       OR p_items IS NULL OR cardinality(p_items)=0
       OR cardinality(p_items)<>(SELECT count(DISTINCT x) FROM unnest(p_items) x)
    THEN RETURN rejection||jsonb_build_object('result_code','selection'); END IF;
    fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_request,
        ARRAY(SELECT x FROM unnest(p_items) x ORDER BY x))::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
    PERFORM id FROM public.users WHERE id=p_actor AND is_active AND role='archive' FOR UPDATE;
    IF NOT FOUND THEN RETURN rejection||jsonb_build_object('result_code','scope'); END IF;
    SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
    IF FOUND THEN
        IF prior.actor_user_id<>p_actor OR prior.command_type<>'grouped_process.found' OR prior.input_hash<>fingerprint
        THEN RETURN rejection||jsonb_build_object('result_code','idempotency_key_reused'); END IF;
        RETURN prior.result_envelope;
    END IF;
    PERFORM id FROM public.archive_requests WHERE id=p_request AND status='processing' FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT FROM public.shipments WHERE request_id=p_request AND status<>'cancelled')
    THEN RETURN rejection||jsonb_build_object('result_code','request'); END IF;
    PERFORM id FROM public.archive_request_items WHERE request_id=p_request AND id=ANY(p_items)
        ORDER BY card_id FOR UPDATE;
    IF cardinality(p_items)<>(SELECT count(*) FROM public.archive_request_items WHERE request_id=p_request
                              AND id=ANY(p_items) AND status='pending' AND reservation_active)
    THEN RETURN rejection||jsonb_build_object('result_code','item'); END IF;
    PERFORM id FROM public.boxes WHERE id IN (
        SELECT m.box_id FROM public.box_card_memberships m JOIN public.archive_request_items i ON i.card_id=m.card_id
        WHERE i.id=ANY(p_items) AND m.removed_at IS NULL
    ) ORDER BY id FOR UPDATE;
    FOR item IN SELECT id FROM public.archive_request_items WHERE id=ANY(p_items) ORDER BY card_id LOOP
        rc:=public.medarchive_grouped_process(p_actor,'found',p_request,item,NULL,NULL);
        IF rc<>'ok' THEN RAISE EXCEPTION 'Cannot confirm selection: %',rc; END IF;
    END LOOP;
    ts:=clock_timestamp();
    outcome:=jsonb_build_object('result_code','success','result_version',1,'command_id',p_command,
        'correlation_id',p_correlation,'completed_at',ts,'result_payload',jsonb_build_object('count',cardinality(p_items)));
    INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'grouped_process.found',fingerprint,outcome,ts);
    RETURN outcome;
END $$;
