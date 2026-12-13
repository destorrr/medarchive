CREATE FUNCTION public.medarchive_box_year_command(
    p_actor uuid,p_box uuid,p_year integer,p_reason text,p_command uuid,p_correlation uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    a public.users%ROWTYPE;
    b public.boxes%ROWTYPE;
    prior public.command_ledger%ROWTYPE;
    ids uuid[];
    fingerprint text;
    outcome jsonb;
    rejection jsonb := jsonb_build_object('result_version',1,'result_payload','{}'::jsonb,
        'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
    ts timestamptz;
    details jsonb;
    correction boolean;
BEGIN
    IF p_command IS NULL OR p_correlation IS NULL OR p_year IS NULL OR p_year NOT BETWEEN 1 AND 9999
        THEN RETURN rejection || jsonb_build_object('result_code','invalid'); END IF;
    p_reason:=nullif(btrim(p_reason),'');
    fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_box,p_year,p_reason)::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
    SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
    IF NOT FOUND OR NOT a.is_active THEN RETURN rejection || jsonb_build_object('result_code','forbidden'); END IF;
    SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
    IF NOT FOUND OR b.status<>'active' OR b.packing_mode<>'initial'
       OR b.current_location_id IS DISTINCT FROM b.origin_location_id
       OR NOT EXISTS (SELECT FROM public.locations WHERE id=b.current_location_id AND is_active AND kind='branch'
           AND (a.role='admin' OR (a.role='branch' AND a.branch_id=branch_id)) FOR UPDATE)
       OR EXISTS (SELECT FROM public.shipment_boxes sb JOIN public.shipments s ON s.id=sb.shipment_id
           WHERE sb.box_id=b.id AND s.handed_over_at IS NOT NULL)
       OR EXISTS (SELECT FROM public.domain_events WHERE aggregate_id=b.id AND event_type='box.shipment_handed_over')
        THEN RETURN rejection || jsonb_build_object('result_code','forbidden'); END IF;
    SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
    IF FOUND AND (prior.actor_user_id<>a.id OR prior.command_type<>'box.year' OR prior.input_hash<>fingerprint)
        THEN RETURN rejection || jsonb_build_object('result_code','idempotency_key_reused'); END IF;
    SELECT array_agg(card_id ORDER BY card_id) INTO ids FROM public.box_card_memberships
        WHERE box_id=b.id AND removed_at IS NULL;
    correction:=ids IS NOT NULL OR p_reason IS NOT NULL;
    IF correction THEN
        PERFORM 1 FROM public.user_permissions WHERE user_id=a.id AND permission_code='card_correct' FOR UPDATE;
        IF NOT FOUND THEN RETURN rejection || jsonb_build_object('result_code','no_grant'); END IF;
        IF p_reason IS NULL THEN RETURN rejection || jsonb_build_object('result_code','reason'); END IF;
    ELSIF a.role<>'branch' THEN RETURN rejection || jsonb_build_object('result_code','forbidden');
    END IF;
    IF prior.command_id IS NOT NULL THEN RETURN prior.result_envelope; END IF;
    IF p_year=b.service_year THEN RETURN rejection || jsonb_build_object('result_code','unchanged'); END IF;
    PERFORM id FROM public.cards WHERE id=ANY(ids) ORDER BY id FOR UPDATE;
    IF EXISTS (SELECT FROM public.cards c WHERE c.id=ANY(ids) AND
       (c.current_location_id IS DISTINCT FROM b.current_location_id OR c.origin_branch_id<>b.origin_branch_id
        OR c.service_year<>b.service_year OR c.status<>'active' OR c.custody_status<>'available'
        OR EXISTS (SELECT FROM public.archive_request_items WHERE card_id=c.id AND reservation_active)
        OR EXISTS (SELECT FROM public.card_writeoff_requests WHERE card_id=c.id AND status IN ('submitted','processing'))))
        THEN RETURN rejection || jsonb_build_object('result_code','unavailable'); END IF;
    BEGIN
        UPDATE public.cards SET service_year=p_year,updated_at=clock_timestamp() WHERE id=ANY(ids);
        UPDATE public.boxes SET service_year=p_year,updated_at=clock_timestamp() WHERE id=b.id;
    EXCEPTION WHEN unique_violation THEN RETURN rejection || jsonb_build_object('result_code','conflict');
    END;
    details:=jsonb_build_object('before',b.service_year,'after',p_year,'reason',p_reason,'box_id',b.id,'command_id',p_command);
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
    VALUES('box.service_year_changed','box',b.id,a.id,details);
    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
        SELECT 'card.service_year_corrected','card',id,a.id,details FROM unnest(ids) id;
    ts:=clock_timestamp();
    outcome:=jsonb_build_object('result_code','success','result_version',1,'command_id',p_command,
        'correlation_id',p_correlation,'completed_at',ts,'result_payload',
        jsonb_build_object('box_id',b.id,'service_year',p_year,'cards',coalesce(cardinality(ids),0)));
    INSERT INTO public.command_ledger VALUES(p_command,p_correlation,a.id,'box.year',fingerprint,outcome,ts);
    RETURN outcome;
END $$;
