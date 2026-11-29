"""B08-1 explicit confirmation before resubmitting a rejected writeoff."""
from alembic import op

revision = "0048_writeoff_retry"
down_revision = "0047_retire_card_placement"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION public.medarchive_writeoff(
        p_actor uuid,p_action text,p_request uuid,p_card uuid,p_reason text,p_comment text,p_role text
    ) RETURNS TABLE(result_code text,request_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        r public.card_writeoff_requests%ROWTYPE;
        c record;
        original record;
        previous_request public.card_writeoff_requests%ROWTYPE;
        rid uuid := p_request;
        cid uuid := p_card;
        expected_role text;
        state text;
        reason_text text := btrim(coalesce(p_reason,''));
        comment_text text := nullif(btrim(coalesce(p_comment,'')),'');
        details jsonb := '{}'::jsonb;
        event_payload jsonb;
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('submit','start','cancel','reject','execute','restore')
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        expected_role:=CASE WHEN p_action='submit' THEN 'central_office'
            WHEN p_action='restore' THEN 'admin' WHEN p_action='cancel' THEN p_role ELSE 'archive' END;
        IF expected_role IS NULL OR (p_action='cancel' AND expected_role NOT IN ('central_office','archive'))
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>expected_role
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF (p_action='submit' AND reason_text NOT IN ('lost','damaged','other'))
            OR (p_action='reject' AND reason_text NOT IN ('basis_not_confirmed','operation_conflict'))
            OR (p_action IN ('cancel','restore') AND reason_text='')
            THEN RETURN QUERY SELECT 'reason'::text,NULL::uuid; RETURN; END IF;
        IF p_action='execute' THEN
            PERFORM 1 FROM public.user_permissions WHERE user_id=a.id AND permission_code='card_writeoff_execute' FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'grant'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_action NOT IN ('submit','restore') THEN
            SELECT * INTO r FROM public.card_writeoff_requests WHERE id=rid FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN; END IF;
            IF r.status<>(CASE WHEN p_action='start' OR (p_action='cancel' AND a.role='central_office')
                THEN 'submitted' ELSE 'processing' END)
                THEN RETURN QUERY SELECT 'state'::text,NULL::uuid; RETURN; END IF;
            cid:=r.card_id;
        END IF;
        IF p_action IN ('submit','execute','restore') THEN
            SELECT k.status,k.custody_status,k.current_shipment_id,l.kind,l.is_active INTO c
                FROM public.cards k LEFT JOIN public.locations l ON l.id=k.current_location_id
                WHERE k.id=cid FOR UPDATE OF k;
            IF NOT FOUND OR c.status<>(CASE WHEN p_action='restore' THEN 'written_off' ELSE 'active' END)
                OR c.custody_status<>'available' OR c.current_shipment_id IS NOT NULL
                OR c.kind IS NULL OR c.kind NOT IN ('central_office','archive') OR c.is_active IS DISTINCT FROM true
                THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.archive_request_items i WHERE i.card_id=cid AND i.reservation_active)
                THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
            IF (p_action<>'execute' AND EXISTS (SELECT 1 FROM public.card_writeoff_requests w WHERE w.card_id=cid AND w.status IN ('submitted','processing')))
                OR EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments s ON s.id=sc.shipment_id
                    WHERE sc.card_id=cid AND sc.received_at IS NULL AND s.status IN ('draft','in_transit','partially_received'))
                OR EXISTS (SELECT 1 FROM public.box_card_memberships m WHERE m.card_id=cid AND m.removed_at IS NULL)
                OR EXISTS (SELECT 1 FROM public.card_placements cp WHERE cp.card_id=cid AND cp.removed_at IS NULL)
                THEN RETURN QUERY SELECT 'conflict'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_action='submit' THEN
            SELECT * INTO previous_request FROM public.card_writeoff_requests
                WHERE card_id=cid ORDER BY requested_at DESC, (SELECT max(e.id) FROM public.domain_events e WHERE e.aggregate_type='card_writeoff_request' AND e.aggregate_id=card_writeoff_requests.id AND e.event_type='card_writeoff_request.submitted') DESC NULLS LAST,id DESC LIMIT 1;
            IF previous_request.status='rejected' AND p_role IS DISTINCT FROM 'rejection_resolved'
                THEN RETURN QUERY SELECT 'retry_confirmation'::text,NULL::uuid; RETURN; END IF;
            INSERT INTO public.card_writeoff_requests(card_id,requested_by,reason_code,comment)
                VALUES(cid,a.id,reason_text,comment_text) RETURNING id INTO rid;
            state:='submitted'; details:=jsonb_build_object('reason_code',reason_text,'comment',comment_text);
            IF previous_request.status='rejected' THEN
                details:=details||jsonb_build_object('previous_rejected_request_id',previous_request.id,'rejection_cause_confirmed_resolved',true);
            END IF;
        ELSIF p_action='start' THEN
            UPDATE public.card_writeoff_requests SET status='processing',processing_by=a.id,processing_at=now() WHERE id=rid;
            state:='processing';
        ELSIF p_action='cancel' THEN
            UPDATE public.card_writeoff_requests SET status='cancelled',resolved_by=a.id,resolved_at=now(),resolution_comment=reason_text WHERE id=rid;
            state:='cancelled'; details:=jsonb_build_object('reason',reason_text);
        ELSIF p_action='reject' THEN
            UPDATE public.card_writeoff_requests SET status='rejected',resolved_by=a.id,resolved_at=now(),
                resolution_reason_code=reason_text,resolution_comment=comment_text WHERE id=rid;
            state:='rejected'; details:=jsonb_build_object('reason_code',reason_text,'comment',comment_text);
        ELSIF p_action='execute' THEN
            UPDATE public.cards SET status='written_off',updated_at=now() WHERE id=cid;
            UPDATE public.card_writeoff_requests SET status='completed',resolved_by=a.id,resolved_at=now() WHERE id=rid;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('card.written_off','card',cid,a.id,jsonb_build_object('request_id',rid,'actor_name',a.full_name));
            state:='completed';
        ELSE
            SELECT e.id,w.id AS original_request_id INTO original FROM public.domain_events e
                JOIN public.card_writeoff_requests w ON w.id::text=e.payload->>'request_id' AND w.card_id=e.aggregate_id
                WHERE e.aggregate_type='card' AND e.aggregate_id=cid AND e.event_type='card.written_off' AND w.status='completed'
                ORDER BY e.id DESC LIMIT 1;
            IF NOT FOUND THEN RETURN QUERY SELECT 'original'::text,NULL::uuid; RETURN; END IF;
            UPDATE public.cards SET status='active',updated_at=now() WHERE id=cid;
            event_payload:=jsonb_build_object('reason',reason_text,'before','written_off','after','active',
                'request_id',original.original_request_id,'original_event_id',original.id,'actor_name',a.full_name);
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,correction_of_event_id,payload)
                VALUES('card.restored','card',cid,a.id,original.id,event_payload);
            INSERT INTO public.admin_security_audit(event_type,actor_user_id,aggregate_type,aggregate_id,payload)
                VALUES('admin.card_restored',a.id,'card',cid,event_payload);
            RETURN QUERY SELECT 'ok'::text,original.original_request_id; RETURN;
        END IF;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('card_writeoff_request.'||state,'card_writeoff_request',rid,a.id,
                jsonb_build_object('card_id',cid,'actor_name',a.full_name,'status',state)||details);
        RETURN QUERY SELECT 'ok'::text,rid;
    END $fn$
    """)


def downgrade():
    raise RuntimeError("Writeoff retry evidence requires verified pre-upgrade restore")
