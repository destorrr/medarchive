"""I10 protected ordinary shipment handover and receipt."""
from alembic import op

revision = "0034_shipment_transport"
down_revision = "0033_shipment_drafts"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_shipment_transport(uuid,text,uuid,uuid)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_shipment_transport(
        p_actor uuid,p_action text,p_ship uuid,p_box uuid
    ) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        sh public.shipments%ROWTYPE;
        src public.locations%ROWTYPE;
        dst public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        courier public.couriers%ROWTYPE;
        bid uuid;
        cid uuid;
        ids uuid[];
        all_cards uuid[] := ARRAY[]::uuid[];
        selected_box_ids uuid[];
        ts timestamptz := clock_timestamp();
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('handover','receive_box','receive')
            THEN RETURN 'action'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN 'actor'; END IF;
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship FOR UPDATE;
        IF NOT FOUND OR sh.request_id IS NOT NULL THEN RETURN 'shipment'; END IF;
        PERFORM 1 FROM public.locations WHERE id IN (sh.from_location_id,sh.to_location_id) ORDER BY id FOR UPDATE;
        SELECT * INTO src FROM public.locations WHERE id=sh.from_location_id;
        SELECT * INTO dst FROM public.locations WHERE id=sh.to_location_id;
        IF src.id IS NULL OR dst.id IS NULL OR NOT src.is_active OR NOT dst.is_active
            THEN RETURN 'location'; END IF;
        IF src.kind NOT IN ('branch','central_office') OR dst.kind<>'archive'
            THEN RETURN 'route'; END IF;
        IF p_action='handover' THEN
            IF sh.status<>'draft' THEN RETURN 'draft'; END IF;
            IF sh.issued_by<>a.id THEN RETURN 'author'; END IF;
            IF a.role<>src.kind OR (src.kind='branch' AND a.branch_id IS DISTINCT FROM src.branch_id)
                THEN RETURN 'scope'; END IF;
            SELECT * INTO courier FROM public.couriers WHERE id=sh.courier_id FOR UPDATE;
            IF NOT FOUND THEN RETURN 'courier'; END IF;
        ELSE
            IF a.role<>'archive' THEN RETURN 'scope'; END IF;
            IF sh.status NOT IN ('in_transit','received') OR (p_action='receive' AND sh.status<>'in_transit')
                THEN RETURN 'shipment'; END IF;
        END IF;
        PERFORM public.medarchive_validate_target_manifest(sh.id);
        IF p_action='receive_box' AND NOT EXISTS (
            SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box)
            THEN RETURN 'manifest'; END IF;
        IF p_action='receive_box' AND EXISTS (
            SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box AND received_at IS NOT NULL)
            THEN RETURN 'ok'; END IF;
        IF p_action<>'handover' AND sh.status<>'in_transit' THEN RETURN 'shipment'; END IF;
        SELECT array_agg(sb.box_id ORDER BY sb.box_id) INTO selected_box_ids FROM public.shipment_boxes sb
            WHERE sb.shipment_id=sh.id AND (p_action<>'receive_box' OR sb.box_id=p_box)
            AND (p_action='handover' OR sb.received_at IS NULL);
        -- Validate the entire selected cargo before making any changes.
        FOREACH bid IN ARRAY coalesce(selected_box_ids,ARRAY[]::uuid[]) LOOP
            SELECT * INTO b FROM public.boxes WHERE id=bid FOR UPDATE;
            IF NOT FOUND THEN RETURN 'box'; END IF;
            IF p_action='handover' THEN
                IF b.status<>'active' OR b.current_location_id IS DISTINCT FROM src.id OR b.current_shipment_id IS NOT NULL
                    THEN RETURN 'box'; END IF;
                IF EXISTS (SELECT 1 FROM public.box_placements WHERE box_id=bid AND removed_at IS NULL)
                    THEN RETURN 'shelf'; END IF;
            ELSE
                IF b.current_shipment_id IS DISTINCT FROM sh.id OR b.current_location_id IS NOT NULL
                    THEN RETURN 'box'; END IF;
            END IF;
            PERFORM 1 FROM public.box_cycles WHERE box_id=bid AND ended_at IS NULL FOR UPDATE;
            PERFORM c.id FROM public.cards c JOIN public.box_card_memberships m ON m.card_id=c.id
                JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
                WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL
                ORDER BY c.id FOR UPDATE OF c;
            IF NOT FOUND THEN RETURN 'empty'; END IF;
            SELECT array_agg(c.id ORDER BY c.id) INTO ids FROM public.cards c
                JOIN public.box_card_memberships m ON m.card_id=c.id JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
                WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL;
            IF p_action='handover' THEN
                IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=ANY(ids) AND (
                    c.status<>'active' OR c.custody_status<>'available' OR c.current_location_id IS DISTINCT FROM src.id
                    OR c.current_shipment_id IS NOT NULL
                    OR EXISTS (SELECT 1 FROM public.archive_request_items i WHERE i.card_id=c.id AND i.reservation_active)
                    OR EXISTS (SELECT 1 FROM public.card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
                    OR EXISTS (SELECT 1 FROM public.card_placements cp WHERE cp.card_id=c.id AND cp.removed_at IS NULL)))
                    THEN RETURN 'card'; END IF;
            ELSE
                IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=ANY(ids) AND
                    (c.current_shipment_id IS DISTINCT FROM sh.id OR c.current_location_id IS NOT NULL))
                    THEN RETURN 'card'; END IF;
            END IF;
            all_cards:=all_cards||ids;
        END LOOP;
        IF p_action='handover' THEN
            UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=sh.id,updated_at=ts WHERE id=ANY(selected_box_ids);
            UPDATE public.cards SET current_location_id=NULL,current_shipment_id=sh.id,updated_at=ts WHERE id=ANY(all_cards);
            UPDATE public.shipments SET status='in_transit',handed_over_at=ts WHERE id=sh.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.handed_over','shipment',sh.id,a.id,jsonb_build_object(
                    'courier_full_name',courier.full_name,'courier_id',courier.id,'boxes',selected_box_ids,
                    'boxed_cards',all_cards,'standalone_cards','[]'::jsonb));
        END IF;
        FOREACH bid IN ARRAY coalesce(selected_box_ids,ARRAY[]::uuid[]) LOOP
            SELECT array_agg(m.card_id ORDER BY m.card_id) INTO ids FROM public.box_card_memberships m
                JOIN public.box_cycles bc ON bc.id=m.box_cycle_id WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL;
            IF p_action='handover' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('box.shipment_handed_over','box',bid,a.id,jsonb_build_object('shipment_id',sh.id,'from_location_id',src.id,'to_location_id',dst.id));
                FOREACH cid IN ARRAY ids LOOP
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('card.shipment_handed_over','card',cid,a.id,jsonb_build_object('shipment_id',sh.id,'box_id',bid,'from_location_id',src.id,'to_location_id',dst.id));
                END LOOP;
            ELSE
                UPDATE public.boxes SET current_location_id=dst.id,current_shipment_id=NULL,updated_at=ts WHERE id=bid;
                UPDATE public.cards SET current_location_id=dst.id,current_shipment_id=NULL,updated_at=ts WHERE id=ANY(ids);
                UPDATE public.shipment_boxes SET received_at=ts,received_by=a.id WHERE shipment_id=sh.id AND box_id=bid;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('shipment.box_received','shipment',sh.id,a.id,jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',bid)),
                          ('box.shipment_received','box',bid,a.id,jsonb_build_object('shipment_id',sh.id,'to_location_id',dst.id));
                FOREACH cid IN ARRAY ids LOOP
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('card.shipment_received','card',cid,a.id,jsonb_build_object('shipment_id',sh.id,'to_location_id',dst.id));
                END LOOP;
            END IF;
        END LOOP;
        IF p_action<>'handover' AND NOT EXISTS (
            SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND received_at IS NULL)
            AND NOT EXISTS (SELECT 1 FROM public.shipment_discrepancies d WHERE d.shipment_id=sh.id AND NOT EXISTS (
                SELECT 1 FROM public.domain_events e WHERE e.aggregate_id=d.shipment_id
                AND e.event_type='shipment.discrepancy_resolved' AND e.payload->>'discrepancy_id'=d.id::text))
        THEN
            UPDATE public.shipments SET status='received',received_by=a.id,received_at=ts WHERE id=sh.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.received','shipment',sh.id,a.id,jsonb_build_object('to_location_id',dst.id));
        END IF;
        RETURN 'ok';
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_shipment_transport(uuid,text,uuid,uuid) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
