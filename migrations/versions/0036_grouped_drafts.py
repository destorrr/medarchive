"""I10 protected P09 draft creation, editing and submission."""
from alembic import op

revision = "0036_grouped_drafts"
down_revision = "0035_shipment_discrepancy"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_grouped_draft(uuid,text,uuid,uuid[])"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_draft(
        p_actor uuid,p_action text,p_request uuid,p_cards uuid[]
    ) RETURNS TABLE(result_code text,request_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        r public.archive_requests%ROWTYPE;
        c record;
        cid uuid;
        rid uuid := p_request;
        selected_ids uuid[] := coalesce(p_cards,ARRAY[]::uuid[]);
        existing_ids uuid[];
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('create','edit','submit')
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'central_office'
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'create' THEN
            SELECT * INTO r FROM public.archive_requests WHERE id=rid FOR UPDATE;
            IF NOT FOUND OR r.status<>'draft' OR r.requested_by IS DISTINCT FROM a.id
                THEN RETURN QUERY SELECT 'draft'::text,NULL::uuid; RETURN; END IF;
            PERFORM 1 FROM public.archive_request_items i
                WHERE i.request_id=rid AND i.status='pending' ORDER BY i.card_id FOR UPDATE;
        ELSE
            rid:=NULL;
        END IF;
        SELECT coalesce(array_agg(i.card_id),ARRAY[]::uuid[]) INTO existing_ids
            FROM public.archive_request_items i WHERE i.request_id=rid AND i.status='pending';
        IF p_action='submit' THEN
            selected_ids:=existing_ids;
            IF cardinality(selected_ids)=0 THEN RETURN QUERY SELECT 'empty'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF cardinality(selected_ids)<>(SELECT count(DISTINCT x) FROM unnest(selected_ids) x)
            THEN RETURN QUERY SELECT 'duplicate'::text,NULL::uuid; RETURN; END IF;
        FOR cid IN SELECT DISTINCT x FROM unnest(existing_ids||selected_ids) x ORDER BY x LOOP
            SELECT k.id,k.status,k.custody_status,k.current_shipment_id,l.kind,l.is_active INTO c
                FROM public.cards k LEFT JOIN public.locations l ON l.id=k.current_location_id
                WHERE k.id=cid FOR UPDATE OF k;
            IF NOT (cid=ANY(selected_ids)) THEN CONTINUE; END IF;
            IF NOT FOUND OR c.status<>'active' OR c.custody_status<>'available'
                OR c.kind IS DISTINCT FROM 'archive' OR c.is_active IS DISTINCT FROM true
                OR c.current_shipment_id IS NOT NULL
                THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.card_writeoff_requests w WHERE w.card_id=cid
                AND w.status IN ('submitted','processing'))
                THEN RETURN QUERY SELECT 'writeoff'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.archive_request_items i WHERE i.card_id=cid
                AND i.reservation_active AND i.request_id IS DISTINCT FROM rid)
                OR EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments s ON s.id=sc.shipment_id
                WHERE sc.card_id=cid AND s.status IN ('draft','in_transit','partially_received'))
                THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
        END LOOP;
        IF p_action='create' THEN
            INSERT INTO public.archive_requests(requested_by,status) VALUES(a.id,'draft') RETURNING id INTO rid;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.created','archive_request',rid,a.id,'{}'::jsonb);
        END IF;
        FOR cid IN SELECT x FROM unnest(existing_ids) x WHERE NOT (x=ANY(selected_ids)) ORDER BY x LOOP
            UPDATE public.archive_request_items i SET status='removed_by_central_office',
                reservation_active=false,resolved_at=now(),resolved_by=a.id,updated_at=now()
                WHERE i.request_id=rid AND i.card_id=cid AND i.status='pending';
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_removed_by_central_office','archive_request',rid,a.id,'{}'::jsonb);
        END LOOP;
        FOR cid IN SELECT x FROM unnest(selected_ids) x WHERE NOT (x=ANY(existing_ids)) ORDER BY x LOOP
            INSERT INTO public.archive_request_items(request_id,card_id,status,reservation_active,added_at,added_by)
                VALUES(rid,cid,'pending',true,now(),a.id);
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_added','archive_request',rid,a.id,'{}'::jsonb);
        END LOOP;
        IF p_action='submit' THEN
            UPDATE public.archive_requests SET status='submitted',updated_at=now() WHERE id=rid;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.submitted','archive_request',rid,a.id,'{}'::jsonb);
        END IF;
        RETURN QUERY SELECT 'ok'::text,rid;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_grouped_draft(uuid,text,uuid,uuid[]) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
