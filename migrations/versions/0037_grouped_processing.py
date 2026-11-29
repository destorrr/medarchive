"""I10 protected P09 processing and item outcomes."""
from alembic import op

revision = "0037_grouped_processing"
down_revision = "0036_grouped_drafts"
branch_labels = None
depends_on = None

PACK = "public.medarchive_grouped_pack(uuid,uuid,uuid,uuid[],text,boolean,uuid)"
COMMAND = "public.medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_pack(p_actor uuid,p_location uuid,p_box uuid,
        p_cards uuid[],p_action text,p_preserve boolean,p_request uuid)
    RETURNS TABLE(result_code text,box_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        l public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        c public.cards%ROWTYPE;
        cy public.box_cycles%ROWTYPE;
        m public.box_card_memberships%ROWTYPE;
        cid uuid;
        bid uuid;
        ts timestamptz := clock_timestamp();
        n integer;
        err text;
    BEGIN
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN QUERY SELECT 'actor'::text,NULL::uuid; RETURN; END IF;
        IF p_request IS NULL OR a.role<>'archive' OR p_action IS NULL OR p_action NOT IN ('add','remove') OR p_cards IS NULL
          OR (p_action<>'create' AND cardinality(p_cards)<>1)
          OR cardinality(p_cards)<>(SELECT count(DISTINCT x) FROM unnest(p_cards) x)
          THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid; RETURN; END IF;
        IF NOT EXISTS (SELECT 1 FROM public.archive_requests r JOIN public.archive_request_items i ON i.request_id=r.id WHERE r.id=p_request AND r.status IN ('submitted','processing') AND i.card_id=p_cards[1] AND i.reservation_active) THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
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
            IF EXISTS (SELECT 1 FROM public.archive_request_items WHERE card_id=cid AND reservation_active AND request_id<>p_request)
              THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' THEN
                IF EXISTS (SELECT 1 FROM public.box_card_memberships bm JOIN public.box_cycles bc ON bc.id=bm.box_cycle_id
                   WHERE bm.card_id=cid AND bm.removed_at IS NULL AND bc.ended_at IS NULL)
                  THEN RETURN QUERY SELECT 'membership'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.card_placements WHERE card_id=cid AND removed_at IS NULL)
                  THEN RETURN QUERY SELECT 'card_shelf'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments sh ON sh.id=sc.shipment_id
                   WHERE sc.card_id=cid AND sh.status IN ('draft','in_transit','partially_received') AND sc.received_at IS NULL)
                  THEN RETURN QUERY SELECT 'card_manifest'::text,NULL::uuid; RETURN; END IF;
            END IF;
        END LOOP;
        IF p_action='create' THEN
            INSERT INTO public.boxes(box_number,current_location_id,status,created_by)
            VALUES('BX-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,16)),l.id,'active',a.id)
            RETURNING * INTO b;
            INSERT INTO public.box_cycles(box_id,cycle_number,started_by) VALUES(b.id,1,a.id) RETURNING * INTO cy;
        ELSE
            SELECT * INTO cy FROM public.box_cycles bc WHERE bc.box_id=b.id AND bc.ended_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN
                IF p_action='remove' THEN RETURN QUERY SELECT 'cycle'::text,NULL::uuid; RETURN; END IF;
                SELECT coalesce(max(bc.cycle_number),0)+1 INTO n FROM public.box_cycles bc WHERE bc.box_id=b.id;
                INSERT INTO public.box_cycles(box_id,cycle_number,started_by) VALUES(b.id,n,a.id) RETURNING * INTO cy;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.cycle_started','box',b.id,a.id,jsonb_build_object('cycle_id',cy.id,'cycle_number',cy.cycle_number));
            END IF;
        END IF;
        IF p_action='remove' THEN
            SELECT * INTO m FROM public.box_card_memberships bm WHERE bm.box_cycle_id=cy.id
              AND bm.card_id=p_cards[1] AND bm.removed_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'not_member'::text,NULL::uuid; RETURN; END IF;
            UPDATE public.box_card_memberships SET removed_at=ts,removed_by=a.id WHERE id=m.id;
            IF NOT EXISTS (SELECT 1 FROM public.box_card_memberships bm WHERE bm.box_cycle_id=cy.id AND bm.removed_at IS NULL) THEN
                UPDATE public.box_cycles SET ended_at=ts,ended_by=a.id WHERE id=cy.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.cycle_closed','box',b.id,a.id,jsonb_build_object('cycle_id',cy.id,'cycle_number',cy.cycle_number));
            END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('card.removed_from_box','card',p_cards[1],a.id,jsonb_build_object('box_id',b.id,'location_id',l.id));
        ELSE
            IF p_action='create' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.created','box',b.id,a.id,jsonb_build_object('box_number',b.box_number,'location_id',l.id,'initial_card_ids',p_cards));
            END IF;
            FOREACH cid IN ARRAY p_cards LOOP
                INSERT INTO public.box_card_memberships(box_cycle_id,card_id,added_by) VALUES(cy.id,cid,a.id);
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('card.added_to_box','card',cid,a.id,jsonb_build_object('box_id',b.id,'location_id',l.id));
            END LOOP;
        END IF;
        RETURN QUERY SELECT 'ok'::text,b.id;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {PACK} FROM PUBLIC")
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_process(
        p_actor uuid,p_action text,p_request uuid,p_item uuid,p_box uuid,p_comment text
    ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        r public.archive_requests%ROWTYPE;
        i public.archive_request_items%ROWTYPE;
        c record;
        m record;
        placement record;
        rc text;
        membership_id uuid;
        source_box uuid;
        previous_status text;
        comment_text text := btrim(coalesce(p_comment,''));
        payload jsonb;
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('start','remove','restore','not_found') THEN RETURN 'action'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN RETURN 'scope'; END IF;
        SELECT * INTO r FROM public.archive_requests WHERE id=p_request FOR UPDATE;
        IF NOT FOUND THEN RETURN 'request'; END IF;
        IF p_action='start' THEN
            IF r.status<>'submitted' THEN RETURN 'request'; END IF;
            IF NOT EXISTS (SELECT 1 FROM public.archive_request_items x WHERE x.request_id=r.id AND x.status='pending')
                THEN RETURN 'empty'; END IF;
            FOR i IN SELECT * FROM public.archive_request_items x WHERE x.request_id=r.id AND x.status='pending'
                ORDER BY x.card_id FOR UPDATE LOOP
                SELECT k.status,k.custody_status,k.current_shipment_id,l.kind,l.is_active INTO c
                    FROM public.cards k LEFT JOIN public.locations l ON l.id=k.current_location_id
                    WHERE k.id=i.card_id FOR UPDATE OF k;
                IF NOT FOUND OR c.status<>'active' OR c.custody_status<>'available'
                    OR c.kind IS DISTINCT FROM 'archive' OR c.is_active IS DISTINCT FROM true OR c.current_shipment_id IS NOT NULL
                    THEN RAISE EXCEPTION 'Карта недоступна в архиве' USING ERRCODE='P0001'; END IF;
                SELECT bm.id,bc.box_id INTO m FROM public.box_card_memberships bm JOIN public.box_cycles bc ON bc.id=bm.box_cycle_id
                    WHERE bm.card_id=i.card_id AND bm.removed_at IS NULL AND bc.ended_at IS NULL;
                membership_id:=m.id; source_box:=m.box_id;
                IF membership_id IS NOT NULL THEN
                    SELECT result_code INTO rc FROM public.medarchive_grouped_pack(a.id,NULL,source_box,ARRAY[i.card_id],'remove',true,r.id);
                    IF rc<>'ok' THEN RAISE EXCEPTION 'Карта недоступна для извлечения: %',rc USING ERRCODE='P0001'; END IF;
                    IF NOT EXISTS (SELECT 1 FROM public.box_cycles bc WHERE bc.box_id=source_box AND bc.ended_at IS NULL) THEN
                        UPDATE public.box_placements bp SET removed_at=clock_timestamp(),removed_by=a.id
                            WHERE bp.box_id=source_box AND bp.removed_at IS NULL RETURNING bp.id,bp.shelf_id INTO placement;
                        IF FOUND THEN
                            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                            VALUES('box.removed_from_archive_shelf','box',source_box,a.id,jsonb_build_object('shelf_id',placement.shelf_id,'placement_id',placement.id));
                        END IF;
                    END IF;
                END IF;
                UPDATE public.archive_request_items SET status='extracted',extracted_at=clock_timestamp(),extracted_by=a.id,
                    source_membership_id=membership_id,updated_at=clock_timestamp() WHERE id=i.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('archive_request.item_extracted','archive_request',r.id,a.id,'{}'::jsonb);
            END LOOP;
            UPDATE public.archive_requests SET status='processing',updated_at=clock_timestamp() WHERE id=r.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.processing_started','archive_request',r.id,a.id,'{}'::jsonb);
            RETURN 'ok';
        END IF;
        IF r.status<>'processing' OR EXISTS (SELECT 1 FROM public.shipments WHERE request_id=r.id) THEN RETURN 'request'; END IF;
        SELECT * INTO i FROM public.archive_request_items WHERE request_id=r.id AND id=p_item FOR UPDATE;
        IF NOT FOUND OR (p_action='restore' AND i.status NOT IN ('not_found','removed_by_archive'))
            OR (p_action<>'restore' AND i.status<>'extracted') THEN RETURN 'item'; END IF;
        payload:=jsonb_build_object('item_id',i.id,'card_id',i.card_id);
        IF p_action='remove' THEN
            IF comment_text='' AND NOT EXISTS (SELECT 1 FROM public.domain_events e WHERE e.aggregate_id=r.id
                AND e.event_type='archive_request.item_removed_by_archive' AND e.payload->>'item_id'=i.id::text)
                THEN RETURN 'comment'; END IF;
            SELECT result_code INTO rc FROM public.medarchive_grouped_pack(a.id,NULL,p_box,ARRAY[i.card_id],'add',false,r.id);
            IF rc<>'ok' THEN RAISE EXCEPTION 'Карта недоступна для возврата: %',rc USING ERRCODE='P0001'; END IF;
            UPDATE public.archive_request_items SET status='removed_by_archive',resolved_at=clock_timestamp(),resolved_by=a.id,
                returned_membership_id=(SELECT bm.id FROM public.box_card_memberships bm WHERE bm.card_id=i.card_id AND bm.removed_at IS NULL),
                updated_at=clock_timestamp() WHERE id=i.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_removed_by_archive','archive_request',r.id,a.id,payload||jsonb_build_object('comment',comment_text,'box_id',p_box));
        ELSIF p_action='restore' THEN
            SELECT bm.id INTO membership_id FROM public.box_card_memberships bm JOIN public.box_cycles bc ON bc.id=bm.box_cycle_id
                WHERE bm.card_id=i.card_id AND bc.box_id=p_box AND bm.removed_at IS NULL AND bc.ended_at IS NULL;
            IF NOT FOUND THEN RETURN 'membership'; END IF;
            SELECT result_code INTO rc FROM public.medarchive_grouped_pack(a.id,NULL,p_box,ARRAY[i.card_id],'remove',true,r.id);
            IF rc<>'ok' THEN RAISE EXCEPTION 'Карта недоступна для извлечения: %',rc USING ERRCODE='P0001'; END IF;
            IF NOT EXISTS (SELECT 1 FROM public.box_cycles bc WHERE bc.box_id=p_box AND bc.ended_at IS NULL) THEN
                UPDATE public.box_placements bp SET removed_at=clock_timestamp(),removed_by=a.id
                    WHERE bp.box_id=p_box AND bp.removed_at IS NULL RETURNING bp.id,bp.shelf_id INTO placement;
                IF FOUND THEN
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('box.removed_from_archive_shelf','box',p_box,a.id,jsonb_build_object('shelf_id',placement.shelf_id,'placement_id',placement.id));
                END IF;
            END IF;
            UPDATE public.archive_request_items SET status='extracted',extracted_at=clock_timestamp(),extracted_by=a.id,
                source_membership_id=membership_id,returned_membership_id=NULL,resolved_at=NULL,resolved_by=NULL,updated_at=clock_timestamp()
                WHERE id=i.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_result_corrected','archive_request',r.id,a.id,
                    payload||jsonb_build_object('previous_status',i.status,'new_status','extracted','membership_id',membership_id));
            RETURN 'ok';
        ELSE
            UPDATE public.archive_request_items SET status='not_found',resolved_at=clock_timestamp(),resolved_by=a.id,
                updated_at=clock_timestamp() WHERE id=i.id;
            IF comment_text<>'' THEN payload:=payload||jsonb_build_object('comment',comment_text); END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.item_marked_not_found','archive_request',r.id,a.id,payload);
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.archive_request_items x WHERE x.request_id=r.id
            AND x.status NOT IN ('not_found','removed_by_archive','removed_by_central_office')) THEN
            UPDATE public.archive_requests SET status='completed',updated_at=clock_timestamp() WHERE id=r.id;
            UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                WHERE request_id=r.id AND reservation_active;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.completed','archive_request',r.id,a.id,'{}'::jsonb);
        END IF;
        RETURN 'ok';
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {COMMAND} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {COMMAND}")
    op.execute(f"DROP FUNCTION {PACK}")
