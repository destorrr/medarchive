"""I10 protected ordinary shipment draft lifecycle."""
from alembic import op

revision = "0033_shipment_drafts"
down_revision = "0032_packing_commands"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_shipment_draft(uuid,text,uuid,uuid,uuid,uuid,uuid[])"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_shipment_draft(
        p_actor uuid,p_action text,p_ship uuid,p_source uuid,p_target uuid,p_courier uuid,p_boxes uuid[]
    ) RETURNS TABLE(result_code text,shipment_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        src public.locations%ROWTYPE;
        dst public.locations%ROWTYPE;
        sh public.shipments%ROWTYPE;
        courier public.couriers%ROWTYPE;
        b public.boxes%ROWTYPE;
        bid uuid;
        selected uuid[];
        ts timestamptz := clock_timestamp();
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('create','add','edit','cancel')
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN QUERY SELECT 'actor'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'create' THEN
            SELECT * INTO sh FROM public.shipments WHERE id=p_ship FOR UPDATE;
            IF NOT FOUND OR sh.status<>'draft' OR sh.request_id IS NOT NULL
                THEN RETURN QUERY SELECT 'draft'::text,NULL::uuid; RETURN; END IF;
            IF sh.issued_by<>p_actor THEN RETURN QUERY SELECT 'author'::text,NULL::uuid; RETURN; END IF;
            p_source:=sh.from_location_id; p_target:=sh.to_location_id;
        END IF;
        PERFORM 1 FROM public.locations WHERE id IN (p_source,p_target) ORDER BY id FOR UPDATE;
        SELECT * INTO src FROM public.locations WHERE id=p_source;
        SELECT * INTO dst FROM public.locations WHERE id=p_target;
        IF src.id IS NULL OR dst.id IS NULL OR NOT src.is_active OR NOT dst.is_active
            THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
        IF src.kind NOT IN ('branch','central_office') OR dst.kind<>'archive'
            THEN RETURN QUERY SELECT 'route'::text,NULL::uuid; RETURN; END IF;
        IF a.role<>src.kind OR (src.kind='branch' AND a.branch_id IS DISTINCT FROM src.branch_id)
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_action IN ('create','edit') THEN
            SELECT * INTO courier FROM public.couriers WHERE id=p_courier FOR UPDATE;
            IF NOT FOUND OR NOT courier.is_active THEN RETURN QUERY SELECT 'courier'::text,NULL::uuid; RETURN; END IF;
        END IF;
        IF p_action IN ('add','edit') THEN
            IF p_boxes IS NULL OR cardinality(p_boxes)=0
                OR (p_action='add' AND cardinality(p_boxes)<>1)
                OR cardinality(p_boxes)<>(SELECT count(DISTINCT x) FROM unnest(p_boxes) x)
                THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid; RETURN; END IF;
            FOR bid IN SELECT x FROM unnest(p_boxes) x ORDER BY x LOOP
                SELECT * INTO b FROM public.boxes WHERE id=bid FOR UPDATE;
                IF NOT FOUND OR b.status<>'active' OR b.current_location_id IS DISTINCT FROM src.id
                    OR b.current_shipment_id IS NOT NULL THEN RETURN QUERY SELECT 'box'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.box_placements bp WHERE bp.box_id=bid AND bp.removed_at IS NULL)
                    THEN RETURN QUERY SELECT 'shelf'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.shipment_boxes sb JOIN public.shipments other ON other.id=sb.shipment_id
                    WHERE sb.box_id=bid AND other.status IN ('draft','in_transit','partially_received','exception')
                    AND sb.received_at IS NULL AND (p_action='add' OR sb.shipment_id<>sh.id))
                    THEN RETURN QUERY SELECT 'manifest'::text,NULL::uuid; RETURN; END IF;
                PERFORM c.id FROM public.cards c JOIN public.box_card_memberships m ON m.card_id=c.id
                    JOIN public.box_cycles bc ON bc.id=m.box_cycle_id WHERE bc.box_id=bid
                    AND bc.ended_at IS NULL AND m.removed_at IS NULL ORDER BY c.id FOR UPDATE OF c;
                IF NOT FOUND THEN RETURN QUERY SELECT 'empty'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.box_card_memberships m JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
                    JOIN public.cards c ON c.id=m.card_id WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL
                    AND (c.status<>'active' OR c.custody_status<>'available' OR c.current_location_id IS DISTINCT FROM src.id
                    OR c.current_shipment_id IS NOT NULL
                    OR EXISTS (SELECT 1 FROM public.archive_request_items i WHERE i.card_id=c.id AND i.reservation_active)
                    OR EXISTS (SELECT 1 FROM public.card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
                    OR EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments ss ON ss.id=sc.shipment_id
                        WHERE sc.card_id=c.id AND ss.status IN ('draft','in_transit','partially_received') AND sc.received_at IS NULL)))
                    THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
            END LOOP;
        END IF;
        IF p_action='create' THEN
            INSERT INTO public.shipments(from_location_id,to_location_id,courier_id,issued_by,status)
                VALUES(src.id,dst.id,courier.id,a.id,'draft') RETURNING * INTO sh;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.created','shipment',sh.id,a.id,jsonb_build_object('from_location_id',src.id,
                    'to_location_id',dst.id,'courier_id',courier.id,'courier_full_name',courier.full_name));
        ELSIF p_action='cancel' THEN
            UPDATE public.shipments SET status='cancelled',cancelled_at=ts,cancelled_by=a.id WHERE id=sh.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.cancelled','shipment',sh.id,a.id,'{}'::jsonb);
        ELSE
            IF p_action='edit' THEN
                UPDATE public.shipments SET courier_id=p_courier WHERE id=sh.id;
                DELETE FROM public.shipment_boxes sb WHERE sb.shipment_id=sh.id AND NOT (sb.box_id=ANY(p_boxes));
            END IF;
            FOREACH bid IN ARRAY p_boxes LOOP
                INSERT INTO public.shipment_boxes(shipment_id,box_id) VALUES(sh.id,bid) ON CONFLICT DO NOTHING;
            END LOOP;
        END IF;
        RETURN QUERY SELECT 'ok'::text,sh.id;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_shipment_draft(uuid,text,uuid,uuid,uuid,uuid,uuid[]) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
