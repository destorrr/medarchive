DROP FUNCTION public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)
-- next
DROP FUNCTION public.medarchive_register_card(uuid,text,text,date,text,text,boolean)
-- next
CREATE FUNCTION public.medarchive_register_card_command(
    p_actor uuid,p_box uuid,p_number text,p_name text,p_birth date,p_phone text,
    p_source text,p_confirmed boolean,p_command uuid,p_correlation uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    a public.users%ROWTYPE;
    b public.boxes%ROWTYPE;
    c public.cards%ROWTYPE;
    prior public.command_ledger%ROWTYPE;
    fingerprint text;
    code text;
    registration text := 'existing';
    place text;
    outcome jsonb;
    rejection jsonb := jsonb_build_object('result_version',1,'result_payload','{}'::jsonb,
        'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
    ts timestamptz;
BEGIN
    p_number := btrim(p_number);
    p_name := btrim(p_name);
    IF p_command IS NULL OR p_correlation IS NULL OR p_box IS NULL OR p_birth IS NULL
       OR nullif(p_name,'') IS NULL OR nullif(p_number,'') IS NULL
       OR p_source IS NULL OR p_source NOT IN ('medical_system_qr','manual')
    THEN RETURN rejection || jsonb_build_object('result_code','invalid'); END IF;
    fingerprint := encode(sha256(convert_to(jsonb_build_array(p_box,p_number,p_name,p_birth,p_phone,
        p_source,p_confirmed)::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
    SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
    IF NOT FOUND OR NOT a.is_active OR a.role<>'branch' THEN RETURN rejection || jsonb_build_object('result_code','forbidden'); END IF;
    SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
    IF NOT FOUND OR b.packing_mode<>'initial' OR b.status<>'active'
       OR b.origin_branch_id IS DISTINCT FROM a.branch_id OR b.current_location_id IS DISTINCT FROM b.origin_location_id
       OR NOT EXISTS (SELECT FROM public.locations WHERE id=b.current_location_id AND is_active
           AND kind='branch' AND branch_id=a.branch_id FOR UPDATE)
    THEN RETURN rejection || jsonb_build_object('result_code','box'); END IF;
    SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
    IF FOUND THEN
        IF prior.actor_user_id<>a.id OR prior.command_type<>'register_card' OR prior.input_hash<>fingerprint
            THEN RETURN rejection || jsonb_build_object('result_code','idempotency_key_reused'); END IF;
        IF NOT EXISTS (SELECT FROM public.cards WHERE id=(prior.result_envelope->'result_payload'->>'card_id')::uuid
                       AND current_location_id=b.current_location_id)
            THEN RETURN rejection || jsonb_build_object('result_code','unavailable'); END IF;
        RETURN prior.result_envelope;
    END IF;
    IF EXISTS (SELECT FROM public.shipment_boxes sb JOIN public.shipments sh ON sh.id=sb.shipment_id
               WHERE sb.box_id=b.id AND sh.status IN ('draft','in_transit','partially_received'))
        THEN RETURN rejection || jsonb_build_object('result_code','box_manifest'); END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array(p_number,p_name,p_birth,
        b.service_year,a.branch_id)::text,741928364));
    SELECT * INTO c FROM public.cards WHERE card_number=p_number AND full_name=p_name
        AND date_of_birth=p_birth AND service_year=b.service_year AND origin_branch_id=a.branch_id FOR UPDATE;
    IF FOUND THEN
        IF c.current_location_id IS DISTINCT FROM b.current_location_id THEN
            SELECT name INTO place FROM public.locations WHERE id=c.current_location_id;
            RETURN rejection || jsonb_build_object('result_code','unavailable',
              'result_payload', jsonb_build_object('location',
                CASE WHEN c.current_shipment_id IS NOT NULL THEN 'В пути' ELSE place END));
        END IF;
        IF c.status<>'active' OR c.custody_status<>'available'
            THEN RETURN rejection || jsonb_build_object('result_code','unavailable'); END IF;
        IF EXISTS (SELECT FROM public.box_card_memberships WHERE box_id=b.id AND card_id=c.id AND removed_at IS NULL)
            THEN registration := 'already_packed'; END IF;
    ELSE
        IF p_source='manual' AND p_confirmed IS DISTINCT FROM true AND EXISTS (
            SELECT FROM public.cards k WHERE k.origin_branch_id=a.branch_id AND (k.current_location_id=b.current_location_id OR EXISTS (
                SELECT FROM public.shipments sh WHERE sh.id=k.current_shipment_id AND sh.status='in_transit'
                  AND b.current_location_id IN (sh.from_location_id,sh.to_location_id)))
              AND btrim(regexp_replace(replace(lower(k.full_name),'ё','е'),'[[:space:]]+',' ','g')) =
                  btrim(regexp_replace(replace(lower(p_name),'ё','е'),'[[:space:]]+',' ','g')))
            THEN RETURN rejection || jsonb_build_object('result_code','confirm'); END IF;
        registration := 'created';
    END IF;
    -- The exception block rolls back BOTH inserts and all events on a packing refusal.
    BEGIN
        IF registration='created' THEN
            INSERT INTO public.cards(card_number,full_name,date_of_birth,phone,origin_branch_id,
                service_year,current_location_id,created_by)
            VALUES(p_number,p_name,p_birth,p_phone,a.branch_id,b.service_year,b.current_location_id,a.id) RETURNING * INTO c;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES(CASE WHEN p_source='manual' THEN 'card.registered_manually' ELSE 'card.registered_from_medical_system_qr' END,
                'card',c.id,a.id,jsonb_build_object('source',p_source,'location_id',b.current_location_id,
                'box_id',b.id,'service_year',b.service_year,'origin_branch_id',a.branch_id));
        END IF;
        IF registration<>'already_packed' THEN
            SELECT result_code INTO code FROM public.medarchive_pack(a.id,NULL,b.id,ARRAY[c.id],'add',false);
            IF code IS DISTINCT FROM 'ok' THEN RAISE EXCEPTION USING ERRCODE='P6801'; END IF;
        END IF;
    EXCEPTION
        WHEN SQLSTATE 'P6801' THEN RETURN rejection || jsonb_build_object('result_code',code);
        WHEN unique_violation THEN RETURN rejection || jsonb_build_object('result_code','conflict');
    END;
    ts:=clock_timestamp();
    outcome:=jsonb_build_object('result_code','success','result_version',1,'command_id',p_command,
        'correlation_id',p_correlation,'completed_at',ts,'result_payload',
        jsonb_build_object('card_id',c.id,'box_id',b.id,'registration_code',registration));
    INSERT INTO public.command_ledger VALUES(p_command,p_correlation,a.id,'register_card',fingerprint,outcome,ts);
    RETURN outcome;
END $$;
