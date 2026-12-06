"""Allow resolved extra-box observations to close ordinary shipments."""
from alembic import op
from sqlalchemy import text

revision = "0064_discrepancy_closure"
down_revision = "0063_request_number"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("""
        CREATE OR REPLACE FUNCTION public.medarchive_rehearsal_discrepancy()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $body$
            DECLARE s record;
            BEGIN
                IF TG_OP <> 'INSERT' THEN
                    RAISE EXCEPTION 'Original discrepancy is immutable' USING ERRCODE='23514';
                END IF;
                SELECT sh.*,src.kind AS source_kind,dst.kind AS target_kind INTO s
                FROM public.shipments sh
                JOIN public.locations src ON src.id=sh.from_location_id
                JOIN public.locations dst ON dst.id=sh.to_location_id
                WHERE sh.id=NEW.shipment_id FOR UPDATE OF sh;
                IF NOT FOUND OR s.source_kind NOT IN ('branch','central_office')
                   OR s.target_kind <> 'archive' OR s.status NOT IN ('in_transit','exception')
                   OR s.handed_over_at IS NULL THEN
                    RAISE EXCEPTION 'Discrepancy requires an outstanding ordinary shipment'
                        USING ERRCODE='23514';
                END IF;
                IF NEW.kind='missing_box' THEN
                    IF NEW.expected_box_id IS NULL OR NEW.observed_box_id IS NOT NULL
                       OR NOT EXISTS (
                           SELECT 1 FROM public.shipment_boxes
                           WHERE shipment_id=s.id AND box_id=NEW.expected_box_id
                             AND received_at IS NULL
                       ) THEN
                        RAISE EXCEPTION 'Missing box must be an outstanding manifest box'
                            USING ERRCODE='23514';
                    END IF;
                ELSIF NEW.kind='extra_box' THEN
                    IF NEW.expected_box_id IS NOT NULL OR NEW.observed_box_id IS NULL OR EXISTS (
                        SELECT 1 FROM public.shipment_boxes
                        WHERE shipment_id=s.id AND box_id=NEW.observed_box_id
                    ) THEN
                        RAISE EXCEPTION 'Extra box cannot be an expected manifest box'
                            USING ERRCODE='23514';
                    END IF;
                END IF;
                RETURN NEW;
            END
            $body$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.medarchive_rehearsal_discrepancy_closure()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $body$
            BEGIN
                IF NEW.status='received' AND EXISTS (
                    SELECT 1 FROM public.shipment_discrepancies d
                    WHERE d.shipment_id=NEW.id AND (
                        (d.kind = 'missing_box' AND NOT EXISTS (
                            SELECT 1 FROM public.shipment_boxes sb
                            WHERE sb.shipment_id=d.shipment_id
                              AND sb.box_id=d.expected_box_id
                              AND public.medarchive_rehearsal_effective_box_receipt(sb.shipment_id,sb.box_id) >= d.recorded_at
                              AND sb.received_by IS NOT NULL
                        )) OR (d.kind <> 'missing_box' AND NOT EXISTS (
                            SELECT 1 FROM public.domain_events e
                            WHERE e.aggregate_type='shipment' AND e.aggregate_id=NEW.id
                              AND e.event_type='shipment.discrepancy_resolved'
                              AND e.payload->>'discrepancy_id'=d.id::text
                        ))
                    )
                ) THEN
                    RAISE EXCEPTION 'Shipment has unresolved discrepancies' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END
            $body$
    """)
    for name in ("medarchive_rehearsal_discrepancy", "medarchive_rehearsal_discrepancy_closure"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    signature = "public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)"
    connection = op.get_bind()
    definition = connection.scalar(text("SELECT pg_get_functiondef(CAST(:signature AS regprocedure))"), {"signature": signature})
    old = "m.box_id IS NOT NULL OR (p_box IS NOT NULL AND NOT EXISTS(SELECT 1 FROM public.boxes WHERE id=p_box))"
    new = "m.box_id IS NOT NULL OR p_box IS NULL OR NOT EXISTS(SELECT 1 FROM public.boxes WHERE id=p_box)"
    if definition.count(old) != 1:
        raise RuntimeError("Unexpected protected discrepancy function")
    connection.exec_driver_sql(definition.replace(old, new))
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")

def downgrade():
    raise RuntimeError("Restore a verified pre-upgrade backup to preserve discrepancy history")
