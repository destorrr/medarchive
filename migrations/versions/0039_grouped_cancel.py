"""I10 protected P09 cancellation before handover."""
from alembic import op

revision = "0039_grouped_cancel"
down_revision = "0038_grouped_fulfillment"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_grouped_cancel(uuid,uuid,text,jsonb)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_cancel(
        p_actor uuid,p_request uuid,p_reason text,p_return_boxes jsonb
    ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        r public.archive_requests%ROWTYPE;
        sh public.shipments%ROWTYPE;
        it record;
        target_box uuid;
        rc text;
        reason_text text := btrim(coalesce(p_reason,''));
    BEGIN
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN 'scope'; END IF;
        SELECT * INTO r FROM public.archive_requests WHERE id=p_request FOR UPDATE;
        IF NOT FOUND OR r.status NOT IN ('draft','submitted','processing') THEN RETURN 'request'; END IF;
        IF r.status='draft' THEN
            IF a.role<>'central_office' OR r.requested_by IS DISTINCT FROM a.id THEN RETURN 'author'; END IF;
        ELSIF a.role<>'archive' OR reason_text='' THEN RETURN 'reason';
        END IF;
        IF p_return_boxes IS NOT NULL AND jsonb_typeof(p_return_boxes)<>'object' THEN RETURN 'box'; END IF;
        SELECT * INTO sh FROM public.shipments WHERE request_id=r.id FOR UPDATE;
        IF FOUND AND (sh.status<>'draft' OR sh.handed_over_at IS NOT NULL) THEN RETURN 'handover'; END IF;
        PERFORM i.id FROM public.archive_request_items i WHERE i.request_id=r.id AND i.reservation_active
            ORDER BY i.card_id FOR UPDATE;
        FOR it IN SELECT i.id,bc.box_id AS source_box_id FROM public.archive_request_items i
            LEFT JOIN public.box_card_memberships m ON m.id=i.source_membership_id
            LEFT JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
            WHERE i.request_id=r.id AND i.reservation_active AND i.status='extracted' ORDER BY i.card_id LOOP
            target_box:=coalesce((p_return_boxes->>it.id::text)::uuid,it.source_box_id);
            IF target_box IS NULL THEN RETURN 'box'; END IF;
        END LOOP;
        IF sh.id IS NOT NULL THEN
            UPDATE public.shipments SET status='cancelled',cancelled_by=a.id,cancelled_at=clock_timestamp() WHERE id=sh.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.cancelled','shipment',sh.id,a.id,jsonb_build_object('request_id',r.id,'reason',reason_text));
        END IF;
        FOR it IN SELECT i.id,i.card_id,i.status,bc.box_id AS source_box_id FROM public.archive_request_items i
            LEFT JOIN public.box_card_memberships m ON m.id=i.source_membership_id
            LEFT JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
            WHERE i.request_id=r.id AND i.reservation_active ORDER BY i.card_id LOOP
            IF it.status='extracted' THEN
                target_box:=coalesce((p_return_boxes->>it.id::text)::uuid,it.source_box_id);
                SELECT result_code INTO rc FROM public.medarchive_grouped_pack(a.id,NULL,target_box,ARRAY[it.card_id],'add',false,r.id);
                IF rc<>'ok' THEN RAISE EXCEPTION 'Карта недоступна для возврата: %',rc USING ERRCODE='P0001'; END IF;
                UPDATE public.archive_request_items SET returned_membership_id=(
                    SELECT m.id FROM public.box_card_memberships m WHERE m.card_id=it.card_id AND m.removed_at IS NULL
                ) WHERE id=it.id;
            END IF;
            IF it.status IN ('pending','extracted') THEN
                UPDATE public.archive_request_items SET status='cancelled',resolved_at=clock_timestamp(),
                    resolved_by=a.id,updated_at=clock_timestamp() WHERE id=it.id;
            END IF;
        END LOOP;
        UPDATE public.archive_requests SET status='cancelled',updated_at=clock_timestamp() WHERE id=r.id;
        UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
            WHERE request_id=r.id AND reservation_active;
        INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('archive_request.cancelled','archive_request',r.id,a.id,
                CASE WHEN r.status='draft' THEN '{}'::jsonb ELSE jsonb_build_object('reason',reason_text) END);
        RETURN 'ok';
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_grouped_cancel(uuid,uuid,text,jsonb) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
