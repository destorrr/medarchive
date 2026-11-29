"""I10 protected P09 fulfillment and receipt."""
from alembic import op

revision = "0038_grouped_fulfillment"
down_revision = "0037_grouped_processing"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid,uuid[])"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_fulfill(
        p_actor uuid,p_action text,p_request uuid,p_ship uuid,p_courier uuid,p_items uuid[]
    ) RETURNS TABLE(result_code text,shipment_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        r public.archive_requests%ROWTYPE;
        sh public.shipments%ROWTYPE;
        k public.cards%ROWTYPE;
        it record;
        parent_id uuid;
        sid uuid := p_ship;
        src uuid;
        dst uuid;
        courier_label text;
        manifest_items jsonb;
        card_ids uuid[];
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('create','courier','handover','receive')
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>(CASE WHEN p_action='receive' THEN 'central_office' ELSE 'archive' END)
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_action='create' THEN parent_id:=p_request;
        ELSE SELECT s.request_id INTO parent_id FROM public.shipments s WHERE s.id=sid; END IF;
        SELECT * INTO r FROM public.archive_requests WHERE id=parent_id FOR UPDATE;
        IF NOT FOUND OR r.status<>'processing' THEN RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN; END IF;
        IF p_action='create' THEN
            IF EXISTS (SELECT 1 FROM public.shipments s WHERE s.request_id=r.id)
                THEN RETURN QUERY SELECT 'request'::text,NULL::uuid; RETURN; END IF;
            SELECT id INTO src FROM public.locations WHERE kind='archive' AND is_active;
            SELECT id INTO dst FROM public.locations WHERE kind='central_office' AND is_active;
            IF src IS NULL OR dst IS NULL THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
        ELSE
            SELECT * INTO sh FROM public.shipments s WHERE s.id=sid FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'shipment'::text,NULL::uuid; RETURN; END IF;
            src:=sh.from_location_id; dst:=sh.to_location_id;
            IF p_action='receive' THEN
                IF sh.status NOT IN ('in_transit','partially_received') OR NOT EXISTS (
                    SELECT 1 FROM public.locations WHERE id=dst AND kind='central_office' AND is_active)
                    THEN RETURN QUERY SELECT 'shipment'::text,NULL::uuid; RETURN; END IF;
            ELSIF sh.status<>'draft' OR sh.issued_by IS DISTINCT FROM a.id
                THEN RETURN QUERY SELECT 'author'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_action IN ('create','courier') THEN
            SELECT full_name INTO courier_label FROM public.couriers WHERE id=p_courier AND is_active FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'courier'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_action='courier' THEN
            UPDATE public.shipments SET courier_id=p_courier WHERE id=sid;
            INSERT INTO public.grouped_fulfillment_courier_snapshot(shipment_id,courier_name)
                VALUES(sid,courier_label) ON CONFLICT ON CONSTRAINT grouped_fulfillment_courier_snapshot_pkey
                DO UPDATE SET courier_name=EXCLUDED.courier_name;
            RETURN QUERY SELECT 'ok'::text,sid; RETURN;
        END IF;
        IF p_action='receive' THEN
            IF p_items IS NULL OR cardinality(p_items)=0 OR cardinality(p_items)<>(SELECT count(DISTINCT x) FROM unnest(p_items) x)
                THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid; RETURN; END IF;
            PERFORM i.id FROM public.archive_request_items i JOIN public.shipment_cards sc ON sc.request_item_id=i.id AND sc.card_id=i.card_id
                WHERE i.request_id=r.id AND sc.shipment_id=sid ORDER BY i.card_id FOR UPDATE OF i,sc;
            IF cardinality(p_items)<>(SELECT count(*) FROM public.archive_request_items i JOIN public.shipment_cards sc
                ON sc.request_item_id=i.id AND sc.card_id=i.card_id WHERE i.request_id=r.id AND sc.shipment_id=sid
                AND i.id=ANY(p_items) AND i.status='issued_pending_receipt' AND sc.received_at IS NULL)
                THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid; RETURN; END IF;
            FOR it IN SELECT i.id,i.card_id FROM public.archive_request_items i WHERE i.request_id=r.id AND i.id=ANY(p_items) ORDER BY i.card_id LOOP
                SELECT * INTO k FROM public.cards WHERE id=it.card_id FOR UPDATE;
                IF NOT FOUND OR k.status<>'active' OR k.current_shipment_id IS DISTINCT FROM sid OR k.current_location_id IS NOT NULL
                    THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
            END LOOP;
            FOR it IN SELECT i.id,i.card_id FROM public.archive_request_items i WHERE i.request_id=r.id AND i.id=ANY(p_items) ORDER BY i.card_id LOOP
                UPDATE public.shipment_cards sc SET received_at=clock_timestamp(),received_by=a.id WHERE sc.shipment_id=sid AND sc.card_id=it.card_id;
                UPDATE public.cards SET current_location_id=dst,current_shipment_id=NULL,updated_at=clock_timestamp() WHERE id=it.card_id;
                UPDATE public.archive_request_items SET status='completed',resolved_at=clock_timestamp(),resolved_by=a.id,updated_at=clock_timestamp() WHERE id=it.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('archive_request.item_received','archive_request',r.id,a.id,jsonb_build_object('item_id',it.id,'card_id',it.card_id,'shipment_id',sid));
            END LOOP;
            IF EXISTS (SELECT 1 FROM public.shipment_cards sc WHERE sc.shipment_id=sid AND sc.received_at IS NULL) THEN
                UPDATE public.shipments SET status='partially_received' WHERE id=sid;
            ELSE
                UPDATE public.shipments SET status='received',received_at=clock_timestamp(),received_by=a.id WHERE id=sid;
                UPDATE public.archive_requests SET status='completed',updated_at=clock_timestamp() WHERE id=r.id;
                UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp() WHERE request_id=r.id AND reservation_active;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('shipment.received','shipment',sid,a.id,jsonb_build_object('request_id',r.id)),
                          ('archive_request.completed','archive_request',r.id,a.id,'{}'::jsonb);
            END IF;
            RETURN QUERY SELECT 'ok'::text,sid; RETURN;
        END IF;
        PERFORM i.id FROM public.archive_request_items i WHERE i.request_id=r.id AND i.status<>'removed_by_central_office' ORDER BY i.card_id FOR UPDATE;
        IF EXISTS (SELECT 1 FROM public.archive_request_items i WHERE i.request_id=r.id
            AND i.status NOT IN ('removed_by_central_office','extracted','not_found','removed_by_archive'))
            THEN RETURN QUERY SELECT 'processing'::text,NULL::uuid; RETURN; END IF;
        SELECT array_agg(i.card_id ORDER BY i.card_id),jsonb_agg(jsonb_build_object('item_id',i.id,'card_id',i.card_id) ORDER BY i.card_id)
            INTO card_ids,manifest_items FROM public.archive_request_items i WHERE i.request_id=r.id AND i.status='extracted';
        IF card_ids IS NULL THEN RETURN QUERY SELECT 'empty'::text,NULL::uuid; RETURN; END IF;
        IF p_action='handover' THEN
            PERFORM public.medarchive_validate_target_manifest(sid);
            SELECT courier_name INTO courier_label FROM public.grouped_fulfillment_courier_snapshot snap WHERE snap.shipment_id=sid;
            IF NOT FOUND THEN RETURN QUERY SELECT 'courier'::text,NULL::uuid; RETURN; END IF;
        END IF;
        FOR it IN SELECT i.id,i.card_id FROM public.archive_request_items i WHERE i.request_id=r.id AND i.status='extracted' ORDER BY i.card_id LOOP
            SELECT * INTO k FROM public.cards WHERE id=it.card_id FOR UPDATE;
            IF NOT FOUND OR k.status<>'active' OR k.custody_status<>'available' OR k.current_location_id IS DISTINCT FROM src
                OR k.current_shipment_id IS NOT NULL
                OR EXISTS (SELECT 1 FROM public.box_card_memberships bm WHERE bm.card_id=k.id AND bm.removed_at IS NULL)
                OR EXISTS (SELECT 1 FROM public.card_placements cp WHERE cp.card_id=k.id AND cp.removed_at IS NULL)
                OR (p_action='create' AND EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments s ON s.id=sc.shipment_id
                    WHERE sc.card_id=k.id AND s.status IN ('draft','in_transit','partially_received')))
                THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
        END LOOP;
        IF p_action='create' THEN
            INSERT INTO public.shipments(from_location_id,to_location_id,courier_id,issued_by,request_id)
                VALUES(src,dst,p_courier,a.id,r.id) RETURNING id INTO sid;
            INSERT INTO public.grouped_fulfillment_courier_snapshot(shipment_id,courier_name) VALUES(sid,courier_label);
            INSERT INTO public.shipment_cards(shipment_id,card_id,request_item_id)
                SELECT sid,i.card_id,i.id FROM public.archive_request_items i WHERE i.request_id=r.id AND i.status='extracted';
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.draft_created','shipment',sid,a.id,jsonb_build_object('request_id',r.id,'courier_id',p_courier,'courier_name',courier_label,'items',manifest_items));
        ELSE
            UPDATE public.shipments SET status='in_transit',handed_over_at=clock_timestamp() WHERE id=sid;
            UPDATE public.archive_request_items SET status='issued_pending_receipt',updated_at=clock_timestamp() WHERE request_id=r.id AND status='extracted';
            UPDATE public.cards SET current_location_id=NULL,current_shipment_id=sid,updated_at=clock_timestamp() WHERE id=ANY(card_ids);
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.handed_over','shipment',sid,a.id,jsonb_build_object('request_id',r.id,'courier_id',sh.courier_id,'courier_name',courier_label,'courier_full_name',courier_label,'card_ids',card_ids));
        END IF;
        RETURN QUERY SELECT 'ok'::text,sid;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_grouped_fulfill(uuid,text,uuid,uuid,uuid,uuid[]) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
