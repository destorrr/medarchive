-- A count (including a mismatch) or a compensation of the latest whole receipt.
CREATE FUNCTION public.medarchive_issue_receipt_command(
    p_actor uuid,p_ship uuid,p_actual integer,p_mismatch boolean,p_event bigint,p_reason text,
    p_command uuid,p_correlation uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    sh public.shipments%ROWTYPE;
    prior public.command_ledger%ROWTYPE;
    original public.domain_events%ROWTYPE;
    correction_id bigint;
    family text:=CASE WHEN p_event IS NULL THEN 'shipment.issue_count' ELSE 'shipment.issue_correct' END;
    fingerprint text;
    expected integer;
    accepted boolean;
    ts timestamptz;
    outcome jsonb;
    payload jsonb;
    rejection jsonb:=jsonb_build_object('result_version',1,'command_id',p_command,'correlation_id',p_correlation,
        'completed_at',clock_timestamp(),'result_payload','{}'::jsonb);
BEGIN
    IF p_command IS NULL OR p_correlation IS NULL OR p_ship IS NULL
       OR (p_event IS NULL AND (p_actual IS NULL OR p_actual<0 OR p_mismatch IS NULL OR p_reason IS NOT NULL))
       OR (p_event IS NOT NULL AND (p_actual IS NOT NULL OR p_mismatch IS NOT NULL
           OR nullif(btrim(p_reason),'') IS NULL OR p_reason !~ '[^[:space:]]'))
       THEN RETURN rejection || jsonb_build_object('result_code','invalid'); END IF;
    fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_ship,p_actual,p_mismatch,p_event,btrim(p_reason))::text,'UTF8')),'hex');
    PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
    PERFORM id FROM public.users WHERE id=p_actor AND is_active AND role IN ('branch','central_office') FOR UPDATE;
    IF NOT FOUND THEN RETURN rejection || jsonb_build_object('result_code','scope'); END IF;
    PERFORM id FROM public.archive_requests WHERE id=(SELECT request_id FROM public.shipments WHERE id=p_ship) FOR UPDATE;
    SELECT * INTO sh FROM public.shipments WHERE id=p_ship AND NOT boxed AND request_id IS NOT NULL FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM public.locations l JOIN public.users a ON a.id=p_actor AND l.kind=a.role
        WHERE l.id=sh.to_location_id AND l.is_active AND l.branch_id IS NOT DISTINCT FROM a.branch_id FOR UPDATE OF l
    ) THEN RETURN rejection || jsonb_build_object('result_code','scope'); END IF;
    SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
    IF FOUND THEN
        IF prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint
            THEN RETURN rejection || jsonb_build_object('result_code','idempotency_key_reused'); END IF;
        RETURN prior.result_envelope;
    END IF;
    IF sh.status<>(CASE WHEN p_event IS NULL THEN 'in_transit' ELSE 'received' END)
        THEN RETURN rejection || jsonb_build_object('result_code','receipt'); END IF;
    PERFORM id FROM public.archive_request_items WHERE request_id=sh.request_id ORDER BY card_id FOR UPDATE;
    PERFORM c.id FROM public.cards c JOIN public.archive_request_items i ON i.card_id=c.id
        WHERE i.request_id=sh.request_id AND i.status<>'removed_by_central_office' ORDER BY c.id FOR UPDATE OF c;
    PERFORM public.medarchive_validate_issue(p_ship);
    SELECT count(*) INTO expected FROM public.shipment_cards WHERE shipment_id=p_ship;
    ts:=clock_timestamp();
    payload:=jsonb_build_object('version',1,'shipment_id',p_ship,'request_id',sh.request_id,'command_id',p_command);
    IF p_event IS NULL THEN
        accepted:=expected=p_actual AND NOT p_mismatch;
        payload:=payload||jsonb_build_object('expected',expected,'actual',p_actual,
            'composition_mismatch',p_mismatch,'accepted',accepted);
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            VALUES('shipment.cards_counted','shipment',p_ship,p_actor,ts,payload);
        IF accepted THEN
            -- Preserve the original pair even after compensation. The shipment carries the effective receipt.
            UPDATE public.shipment_cards SET received_at=ts,received_by=p_actor
                WHERE shipment_id=p_ship AND received_at IS NULL;
            UPDATE public.shipments SET status='received',received_by=p_actor,received_at=ts WHERE id=p_ship;
            UPDATE public.cards c SET current_location_id=sh.to_location_id,current_shipment_id=NULL,updated_at=ts
                FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship AND sc.card_id=c.id;
            UPDATE public.archive_request_items SET status='completed',resolved_at=ts,resolved_by=p_actor,updated_at=ts
                WHERE request_id=sh.request_id AND status='issued_pending_receipt';
            UPDATE public.archive_requests SET status='completed',updated_at=ts WHERE id=sh.request_id;
            UPDATE public.archive_request_items SET reservation_active=false,updated_at=ts
                WHERE request_id=sh.request_id AND reservation_active;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                SELECT 'card.shipment_received','card',card_id,p_actor,ts,payload||jsonb_build_object('to_location_id',sh.to_location_id)
                FROM public.shipment_cards WHERE shipment_id=p_ship;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                SELECT 'archive_request.item_received','archive_request',sh.request_id,p_actor,ts,
                    payload||jsonb_build_object('item_id',request_item_id,'card_id',card_id)
                FROM public.shipment_cards WHERE shipment_id=p_ship;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                VALUES('archive_request.completed','archive_request',sh.request_id,p_actor,ts,payload),
                      ('shipment.received','shipment',p_ship,p_actor,ts,payload||jsonb_build_object('to_location_id',sh.to_location_id));
        END IF;
    ELSE
        SELECT * INTO original FROM public.domain_events WHERE aggregate_type='shipment' AND aggregate_id=p_ship
            AND event_type='shipment.received' ORDER BY id DESC LIMIT 1;
        IF original.id IS DISTINCT FROM p_event OR original.occurred_at IS DISTINCT FROM sh.received_at
           OR EXISTS (SELECT FROM public.domain_events WHERE correction_of_event_id=p_event)
           THEN RETURN rejection || jsonb_build_object('result_code','original'); END IF;
        -- Also catch round trips (e.g. packed then unpacked, or external custody then returned).
        IF EXISTS (
            SELECT FROM public.shipment_cards sc JOIN public.cards c ON c.id=sc.card_id
            WHERE sc.shipment_id=p_ship AND (c.current_location_id IS DISTINCT FROM sh.to_location_id
              OR c.status<>'active' OR c.custody_status<>'available' OR c.updated_at IS DISTINCT FROM original.occurred_at
              OR EXISTS (SELECT FROM public.domain_events e WHERE e.aggregate_type='card' AND e.aggregate_id=c.id AND e.id>p_event)
              OR EXISTS (SELECT FROM public.box_card_memberships m WHERE m.card_id=c.id
                         AND (m.removed_at IS NULL OR m.added_at>original.occurred_at OR m.removed_at>original.occurred_at))
              OR EXISTS (SELECT FROM public.card_placements cp WHERE cp.card_id=c.id AND cp.removed_at IS NULL)
              OR EXISTS (SELECT FROM public.card_writeoff_requests w WHERE w.card_id=c.id
                         AND (w.status IN ('submitted','processing') OR w.requested_at>original.occurred_at)))
        ) OR EXISTS (
            SELECT FROM public.archive_request_items i JOIN public.archive_request_items j ON j.card_id=i.card_id
            WHERE i.request_id=sh.request_id AND i.status<>'removed_by_central_office'
              AND j.request_id<>i.request_id AND j.reservation_active
        ) THEN RETURN rejection || jsonb_build_object('result_code','subsequent'); END IF;
        payload:=payload||jsonb_build_object('original_event_id',p_event,'reason',btrim(p_reason));
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,correction_of_event_id,payload)
            VALUES('shipment.receipt_corrected','shipment',p_ship,p_actor,ts,p_event,payload) RETURNING id INTO correction_id;
        payload:=payload||jsonb_build_object('correction_event_id',correction_id);
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            VALUES('shipment.reopened','shipment',p_ship,p_actor,ts,jsonb_build_object(
                'previous_received_by',sh.received_by,'previous_received_at',sh.received_at,'correction_event_id',correction_id)),
                ('archive_request.receipt_corrected','archive_request',sh.request_id,p_actor,ts,payload);
        UPDATE public.shipments SET status='in_transit',received_by=NULL,received_at=NULL WHERE id=p_ship;
        UPDATE public.cards c SET current_location_id=NULL,current_shipment_id=p_ship,updated_at=ts
            FROM public.shipment_cards sc WHERE sc.shipment_id=p_ship AND sc.card_id=c.id;
        UPDATE public.archive_requests SET status='processing',updated_at=ts WHERE id=sh.request_id;
        UPDATE public.archive_request_items SET reservation_active=true,updated_at=ts
            WHERE request_id=sh.request_id AND status<>'removed_by_central_office';
        UPDATE public.archive_request_items SET status='issued_pending_receipt',resolved_at=NULL,resolved_by=NULL,updated_at=ts
            WHERE request_id=sh.request_id AND status='completed';
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            SELECT 'card.receipt_corrected','card',card_id,p_actor,ts,payload FROM public.shipment_cards WHERE shipment_id=p_ship;
    END IF;
    outcome:=jsonb_build_object('result_code','success','result_version',1,'command_id',p_command,
        'correlation_id',p_correlation,'completed_at',clock_timestamp(),'result_payload',payload);
    INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,clock_timestamp());
    RETURN outcome;
END $$;
