"""Archive V14: clear a missing-box mark before confirming receipt."""
from alembic import op
from sqlalchemy import text

revision = "0061_missing_box_receipt"
down_revision = "0060_box_numbers"
branch_labels = None
depends_on = None

DISCREPANCY = "public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint)"
TRANSPORT = "public.medarchive_shipment_transport(uuid,text,uuid,uuid)"
OLD = """            IF d.kind='missing_box' AND NOT EXISTS (SELECT 1 FROM public.shipment_boxes
                WHERE shipment_id=sh.id AND box_id=d.expected_box_id AND public.medarchive_rehearsal_effective_box_receipt(sh.id,box_id) IS NOT NULL)
                THEN RETURN 'missing'; END IF;"""
ANCHOR = "        -- Validate the entire selected cargo before making any changes."
GUARD = """        IF p_action<>'handover' AND EXISTS (
            SELECT 1 FROM public.shipment_discrepancies d
            WHERE d.shipment_id=sh.id AND d.kind='missing_box'
              AND d.expected_box_id=ANY(selected_box_ids)
              AND NOT EXISTS (SELECT 1 FROM public.domain_events e
                  WHERE e.aggregate_id=sh.id AND e.event_type='shipment.discrepancy_resolved'
                    AND e.payload->>'discrepancy_id'=d.id::text))
            THEN RETURN 'missing'; END IF;
"""


def _replace(signature, old, new):
    connection = op.get_bind()
    definition = connection.scalar(text("SELECT pg_get_functiondef(CAST(:signature AS regprocedure))"), {"signature": signature})
    if definition.count(old) != 1:
        raise RuntimeError("Unexpected protected shipment function: " + signature)
    connection.exec_driver_sql(definition.replace(old, new))


def upgrade():
    _replace(DISCREPANCY, OLD, "")
    _replace(TRANSPORT, ANCHOR, GUARD + ANCHOR)


def downgrade():
    raise RuntimeError("Restore a verified pre-upgrade backup to preserve discrepancy history")
