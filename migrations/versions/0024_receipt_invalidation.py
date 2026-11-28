"""E4 additive receipt invalidation evidence; no automatic movement or closure."""
from alembic import op

revision = "0024_receipt_invalidation"
down_revision = "0023_transport_pointer_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.box_receipt_invalidations (
            receipt_event_id bigint PRIMARY KEY REFERENCES public.domain_events(id) ON DELETE RESTRICT,
            correction_event_id bigint NOT NULL UNIQUE REFERENCES public.domain_events(id) ON DELETE RESTRICT,
            shipment_id uuid NOT NULL,
            box_id uuid NOT NULL,
            invalidated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            invalidated_by uuid NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
            FOREIGN KEY (shipment_id, box_id)
                REFERENCES public.shipment_boxes(shipment_id, box_id) ON DELETE RESTRICT
        )
    """)
    op.execute("""
        CREATE FUNCTION public.medarchive_guard_receipt_invalidation()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $body$
        DECLARE r record; c record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'Receipt invalidation history is immutable' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.shipments WHERE id=NEW.shipment_id FOR UPDATE;
            SELECT * INTO r FROM public.domain_events WHERE id=NEW.receipt_event_id;
            SELECT * INTO c FROM public.domain_events WHERE id=NEW.correction_event_id;
            IF r.id IS NULL OR c.id IS NULL
               OR r.event_type IS DISTINCT FROM 'shipment.box_received'
               OR c.event_type IS DISTINCT FROM 'shipment.box_receipt_corrected'
               OR r.correction_of_event_id IS NOT NULL
               OR c.correction_of_event_id IS DISTINCT FROM r.id
               OR r.aggregate_type IS DISTINCT FROM 'shipment'
               OR c.aggregate_type IS DISTINCT FROM 'shipment'
               OR r.aggregate_id IS DISTINCT FROM NEW.shipment_id
               OR c.aggregate_id IS DISTINCT FROM NEW.shipment_id
               OR r.payload->>'box_id' IS DISTINCT FROM NEW.box_id::text
               OR c.payload->>'box_id' IS DISTINCT FROM NEW.box_id::text
               OR r.payload->>'shipment_id' IS DISTINCT FROM NEW.shipment_id::text
               OR c.payload->>'shipment_id' IS DISTINCT FROM NEW.shipment_id::text
               OR c.payload->'original_event_id' IS DISTINCT FROM to_jsonb(r.id)
               OR r.payload->'version' IS DISTINCT FROM '1'::jsonb
               OR c.payload->'version' IS DISTINCT FROM '1'::jsonb
               OR r.actor_user_id IS NULL OR c.actor_user_id IS NULL
               OR c.occurred_at < r.occurred_at OR NEW.invalidated_at < c.occurred_at
               OR NOT EXISTS (
                   SELECT 1 FROM public.shipments s
                   JOIN public.locations src ON src.id=s.from_location_id
                   JOIN public.locations dst ON dst.id=s.to_location_id
                   JOIN public.shipment_boxes sb ON sb.shipment_id=s.id
                   WHERE s.id=NEW.shipment_id AND sb.box_id=NEW.box_id
                   AND s.handed_over_at IS NOT NULL
                   AND src.kind IN ('branch','central_office') AND dst.kind='archive'
                   AND sb.received_at IS NOT NULL AND sb.received_by=r.actor_user_id
               ) THEN
                RAISE EXCEPTION 'Invalid receipt correction evidence' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END
        $body$
    """)
    op.execute("""
        CREATE TRIGGER trg_receipt_invalidation_history
        BEFORE INSERT OR UPDATE OR DELETE ON public.box_receipt_invalidations
        FOR EACH ROW EXECUTE FUNCTION public.medarchive_guard_receipt_invalidation()
    """)
    op.execute("REVOKE ALL ON public.box_receipt_invalidations FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_guard_receipt_invalidation() FROM PUBLIC")


def downgrade() -> None:
    op.execute("""
        DO $body$
        BEGIN
            LOCK TABLE public.box_receipt_invalidations IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM public.box_receipt_invalidations) THEN
                RAISE EXCEPTION 'Cannot downgrade populated receipt invalidation history';
            END IF;
        END
        $body$
    """)
    op.execute("DROP TABLE public.box_receipt_invalidations")
    op.execute("DROP FUNCTION public.medarchive_guard_receipt_invalidation()")
