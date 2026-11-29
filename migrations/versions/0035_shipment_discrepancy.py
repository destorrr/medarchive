"""I10 protected ordinary shipment discrepancies and receipt history."""
from alembic import op

revision = "0035_shipment_discrepancy"
down_revision = "0034_shipment_transport"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_shipment_discrepancy(
        p_actor uuid,p_action text,p_ship uuid,p_box uuid,p_discrepancy uuid,p_reason text,p_event bigint
    ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        sh public.shipments%ROWTYPE;
        src public.locations%ROWTYPE;
        dst public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        m public.shipment_boxes%ROWTYPE;
        d public.shipment_discrepancies%ROWTYPE;
        e public.domain_events%ROWTYPE;
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('record','resolve','correct','reconfirm') THEN RETURN 'action'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN RETURN 'scope'; END IF;
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship FOR UPDATE;
        IF NOT FOUND OR sh.request_id IS NOT NULL OR sh.status NOT IN ('in_transit','received')
            OR (p_action='record' AND sh.status<>'in_transit') THEN RETURN 'shipment'; END IF;
        PERFORM 1 FROM public.locations WHERE id IN (sh.from_location_id,sh.to_location_id) ORDER BY id FOR UPDATE;
        SELECT * INTO src FROM public.locations WHERE id=sh.from_location_id;
        SELECT * INTO dst FROM public.locations WHERE id=sh.to_location_id;
        IF NOT src.is_active OR NOT dst.is_active OR src.kind NOT IN ('branch','central_office') OR dst.kind<>'archive'
            THEN RETURN 'route'; END IF;
        IF p_action='resolve' THEN
            SELECT * INTO d FROM public.shipment_discrepancies WHERE id=p_discrepancy AND shipment_id=sh.id FOR UPDATE;
            IF NOT FOUND THEN RETURN 'discrepancy'; END IF;
            IF d.kind='missing_box' AND NOT EXISTS (SELECT 1 FROM public.shipment_boxes
                WHERE shipment_id=sh.id AND box_id=d.expected_box_id AND received_at IS NOT NULL)
                THEN RETURN 'missing'; END IF;
            IF NOT EXISTS (SELECT 1 FROM public.domain_events WHERE aggregate_id=sh.id
                AND event_type='shipment.discrepancy_resolved' AND payload->>'discrepancy_id'=d.id::text)
            THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.discrepancy_resolved','shipment',sh.id,a.id,jsonb_build_object('discrepancy_id',d.id));
            END IF;
            IF sh.status='in_transit' AND NOT EXISTS (
                SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND received_at IS NULL)
                AND NOT EXISTS (SELECT 1 FROM public.shipment_cards WHERE shipment_id=sh.id)
                AND NOT EXISTS (SELECT 1 FROM public.shipment_discrepancies x WHERE x.shipment_id=sh.id AND NOT EXISTS (
                    SELECT 1 FROM public.domain_events y WHERE y.aggregate_id=sh.id
                    AND y.event_type='shipment.discrepancy_resolved' AND y.payload->>'discrepancy_id'=x.id::text))
            THEN
                UPDATE public.shipments SET status='received',received_by=a.id,received_at=clock_timestamp() WHERE id=sh.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.received','shipment',sh.id,a.id,jsonb_build_object('to_location_id',dst.id));
            END IF;
            RETURN 'ok';
        END IF;
        SELECT * INTO m FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box FOR UPDATE;
        IF p_action='record' THEN
            IF p_reason='missing_box' THEN
                IF m.box_id IS NULL OR m.received_at IS NOT NULL THEN RETURN 'missing'; END IF;
                INSERT INTO public.shipment_discrepancies(shipment_id,kind,expected_box_id,recorded_by)
                VALUES(sh.id,p_reason,p_box,a.id);
            ELSIF p_reason='extra_box' THEN
                IF m.box_id IS NOT NULL OR (p_box IS NOT NULL AND NOT EXISTS(SELECT 1 FROM public.boxes WHERE id=p_box))
                    THEN RETURN 'extra'; END IF;
                INSERT INTO public.shipment_discrepancies(shipment_id,kind,observed_box_id,recorded_by)
                VALUES(sh.id,p_reason,p_box,a.id);
            ELSE RETURN 'reason';
            END IF;
            RETURN 'ok';
        END IF;
        SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
        IF NOT FOUND OR m.box_id IS NULL OR m.received_at IS NULL THEN RETURN 'receipt'; END IF;
        SELECT * INTO e FROM public.domain_events WHERE aggregate_type='shipment' AND aggregate_id=sh.id
            AND event_type IN ('shipment.box_received','shipment.box_receipt_corrected')
            AND payload->>'box_id'=p_box::text ORDER BY id DESC LIMIT 1;
        IF p_action='correct' THEN
            IF p_reason IS NULL OR p_reason NOT IN ('wrong_box','erroneous_confirmation') THEN RETURN 'reason'; END IF;
            IF e.id IS NULL OR e.id IS DISTINCT FROM p_event OR e.event_type<>'shipment.box_received'
                OR e.correction_of_event_id IS NOT NULL OR e.actor_user_id IS NULL OR e.occurred_at IS NULL
                OR e.payload->'version' IS DISTINCT FROM '1'::jsonb
                OR e.payload->>'shipment_id' IS DISTINCT FROM sh.id::text
                OR EXISTS (SELECT 1 FROM public.domain_events WHERE correction_of_event_id=p_event
                    AND event_type='shipment.box_receipt_corrected') THEN RETURN 'original'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,correction_of_event_id,payload)
            VALUES('shipment.box_receipt_corrected','shipment',sh.id,a.id,p_event,
                jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',p_box,'original_event_id',p_event,'reason_code',p_reason));
        ELSE
            IF b.current_location_id IS DISTINCT FROM dst.id OR b.current_shipment_id IS NOT NULL THEN RETURN 'box'; END IF;
            IF e.id IS NULL OR e.event_type<>'shipment.box_receipt_corrected' THEN RETURN 'original'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('shipment.box_received','shipment',sh.id,a.id,jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',p_box));
        END IF;
        RETURN 'ok';
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
