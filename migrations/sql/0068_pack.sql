DROP FUNCTION public.medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid)
-- next
DROP FUNCTION public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean)
-- next
CREATE OR REPLACE FUNCTION public.medarchive_pack(p_actor uuid, p_location uuid, p_box uuid, p_cards uuid[], p_action text, p_preserve boolean, p_year integer DEFAULT NULL, p_request uuid DEFAULT NULL)
 RETURNS TABLE(result_code text, box_id uuid)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    DECLARE
        a public.users%ROWTYPE;
        l public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        c public.cards%ROWTYPE;
        m public.box_card_memberships%ROWTYPE;
        cid uuid;
        bid uuid;
        ts timestamptz := clock_timestamp();
    BEGIN
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN QUERY SELECT 'actor'::text,NULL::uuid; RETURN; END IF;
        IF p_action IS NULL OR p_action NOT IN ('create','add','remove') OR p_cards IS NULL
          OR (p_action<>'create' AND cardinality(p_cards)<>1)
          OR cardinality(p_cards)<>(SELECT count(DISTINCT x) FROM unnest(p_cards) x)
          THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid; RETURN; END IF;
        IF p_request IS NOT NULL AND (a.role<>'archive' OR p_action='create' OR NOT EXISTS (
            SELECT FROM public.archive_requests r JOIN public.archive_request_items i ON i.request_id=r.id
            WHERE r.id=p_request AND r.status IN ('submitted','processing') AND i.card_id=p_cards[1]
              AND i.reservation_active)) THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
        IF p_year IS NOT NULL AND (a.role<>'branch' OR p_action<>'create' OR p_year NOT BETWEEN 1 AND 9999)
          THEN RETURN QUERY SELECT 'year'::text,NULL::uuid; RETURN; END IF;
        IF p_action='create' THEN
            SELECT * INTO l FROM public.locations WHERE id=p_location FOR UPDATE;
        ELSE
            SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
            IF NOT FOUND OR b.status<>'active' OR b.current_location_id IS NULL OR b.current_shipment_id IS NOT NULL
              THEN RETURN QUERY SELECT 'box'::text,NULL::uuid; RETURN; END IF;
            SELECT * INTO l FROM public.locations WHERE id=b.current_location_id FOR UPDATE;
        END IF;
        IF NOT FOUND OR NOT l.is_active THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
        IF a.role<>l.kind OR (l.kind='branch' AND a.branch_id IS DISTINCT FROM l.branch_id)
          THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'create' THEN
            IF EXISTS (SELECT 1 FROM public.box_placements bp WHERE bp.box_id=b.id AND bp.removed_at IS NULL)
              AND NOT (l.kind='archive' AND (p_action='add' OR p_preserve IS TRUE))
              THEN RETURN QUERY SELECT 'shelf'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.shipment_boxes sb JOIN public.shipments sh ON sh.id=sb.shipment_id
                WHERE sb.box_id=b.id AND sh.status IN ('draft','in_transit','partially_received','exception') AND sb.received_at IS NULL)
              THEN RETURN QUERY SELECT 'box_manifest'::text,NULL::uuid; RETURN; END IF;
        END IF;
        FOR cid IN SELECT x FROM unnest(p_cards) x ORDER BY x LOOP
            SELECT * INTO c FROM public.cards WHERE id=cid FOR UPDATE;
            IF NOT FOUND OR c.current_location_id IS DISTINCT FROM l.id OR c.current_shipment_id IS NOT NULL
              OR (p_action<>'remove' AND c.status<>'active')
              THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' AND c.custody_status<>'available'
              THEN RETURN QUERY SELECT 'external'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.card_writeoff_requests WHERE card_id=cid AND status IN ('submitted','processing'))
              THEN RETURN QUERY SELECT 'writeoff'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.archive_request_items WHERE card_id=cid AND reservation_active AND request_id IS DISTINCT FROM p_request)
              THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' AND l.kind='branch' AND c.origin_branch_id<>l.branch_id
              THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' AND coalesce(b.service_year,p_year)<>c.service_year
              THEN RETURN QUERY SELECT 'year'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' THEN
                IF EXISTS (SELECT 1 FROM public.box_card_memberships bm
                   WHERE bm.card_id=cid AND bm.removed_at IS NULL)
                  THEN RETURN QUERY SELECT 'membership'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.card_placements WHERE card_id=cid AND removed_at IS NULL)
                  THEN RETURN QUERY SELECT 'card_shelf'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments sh ON sh.id=sc.shipment_id
                   WHERE sc.card_id=cid AND sh.status IN ('draft','in_transit','partially_received') AND sc.received_at IS NULL)
                  THEN RETURN QUERY SELECT 'card_manifest'::text,NULL::uuid; RETURN; END IF;
            END IF;
        END LOOP;
        IF p_action='create' THEN
            INSERT INTO public.boxes(box_number,current_location_id,status,created_by,origin_location_id,origin_branch_id,packing_mode,service_year)
            VALUES('BX-'||nextval('public.medarchive_box_number_seq'::regclass)::text,l.id,'active',a.id,l.id,l.branch_id,
                CASE WHEN p_year IS NULL THEN 'mixed' ELSE 'initial' END,p_year)
            RETURNING * INTO b;
        END IF;
        IF p_action='remove' THEN
            SELECT * INTO m FROM public.box_card_memberships bm WHERE bm.box_id=b.id
              AND bm.card_id=p_cards[1] AND bm.removed_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'not_member'::text,NULL::uuid; RETURN; END IF;
            UPDATE public.box_card_memberships SET removed_at=ts,removed_by=a.id WHERE id=m.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('card.removed_from_box','card',p_cards[1],a.id,jsonb_build_object('box_id',b.id,'location_id',l.id));
        ELSE
            IF p_action='create' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.created','box',b.id,a.id,jsonb_build_object('box_number',b.box_number,'location_id',l.id,'initial_card_ids',p_cards,
                    'mode',b.packing_mode,'service_year',b.service_year,'origin_branch_id',l.branch_id));
            END IF;
            FOREACH cid IN ARRAY p_cards LOOP
                INSERT INTO public.box_card_memberships(box_id,card_id,added_by) VALUES(b.id,cid,a.id);
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('card.added_to_box','card',cid,a.id,jsonb_build_object('box_id',b.id,'location_id',l.id));
            END LOOP;
        END IF;
        RETURN QUERY SELECT 'ok'::text,b.id;
    END $function$
-- next
CREATE OR REPLACE FUNCTION public.medarchive_grouped_pack(p_actor uuid, p_location uuid, p_box uuid, p_cards uuid[], p_action text, p_preserve boolean, p_request uuid)
 RETURNS TABLE(result_code text, box_id uuid)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
BEGIN
    IF p_request IS NULL THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
    RETURN QUERY SELECT * FROM public.medarchive_pack(p_actor,p_location,p_box,p_cards,p_action,p_preserve,NULL,p_request);
END $function$
-- next
CREATE OR REPLACE FUNCTION public.medarchive_pack_command(p_actor uuid, p_location uuid, p_box uuid, p_cards uuid[], p_action text, p_preserve boolean, p_command uuid, p_correlation uuid, p_year integer DEFAULT NULL)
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
        bid uuid;
        inputs jsonb;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('create','add','remove') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'pack.'||p_action;
        -- Preserve the 0067 fingerprint for unchanged operations and their replays.
        inputs := jsonb_build_object('location',p_location,'box',p_box,
            'cards',ARRAY(SELECT x FROM unnest(coalesce(p_cards,ARRAY[]::uuid[])) x ORDER BY x),
            'preserve',p_preserve);
        IF p_year IS NOT NULL THEN inputs := inputs || jsonb_build_object('year',p_year); END IF;
        fingerprint := encode(sha256(convert_to(inputs::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.boxes b JOIN public.locations l ON l.id=b.current_location_id WHERE b.id=(prior.result_envelope->'result_payload'->>'box_id')::uuid AND l.is_active AND l.kind=a.role AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id)) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.box_id INTO code,bid FROM public.medarchive_pack(p_actor,p_location,p_box,p_cards,p_action,p_preserve,p_year) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('box_id',bid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $function$
