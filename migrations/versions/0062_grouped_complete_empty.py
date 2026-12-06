"""Archive V14: explicit completion without dispatch."""
from alembic import op
from sqlalchemy import text

revision = "0062_grouped_complete_empty"
down_revision = "0061_missing_box_receipt"
branch_labels = None
depends_on = None

PROCESS = "public.medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text)"
LEDGER = "public.medarchive_grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid)"
ACTIONS = "('start','remove','restore','not_found')"
NEW_ACTIONS = "('start','remove','restore','not_found','complete_empty')"
AUTO_CLOSE = """        IF NOT EXISTS (SELECT 1 FROM public.archive_request_items x WHERE x.request_id=r.id
            AND x.status NOT IN ('not_found','removed_by_archive','removed_by_central_office')) THEN
            UPDATE public.archive_requests SET status='completed',updated_at=clock_timestamp() WHERE id=r.id;
            UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                WHERE request_id=r.id AND reservation_active;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.completed','archive_request',r.id,a.id,'{}'::jsonb);
        END IF;
"""
ANCHOR = "        SELECT * INTO i FROM public.archive_request_items WHERE request_id=r.id AND id=p_item FOR UPDATE;"
COMPLETE = """        IF p_action='complete_empty' THEN
            IF EXISTS (SELECT 1 FROM public.archive_request_items x WHERE x.request_id=r.id
                AND x.status NOT IN ('not_found','removed_by_archive','removed_by_central_office'))
                OR NOT EXISTS (SELECT 1 FROM public.archive_request_items x WHERE x.request_id=r.id
                AND x.status IN ('not_found','removed_by_archive')) THEN RETURN 'item'; END IF;
        IF NOT EXISTS (SELECT 1 FROM public.archive_request_items x WHERE x.request_id=r.id
            AND x.status NOT IN ('not_found','removed_by_archive','removed_by_central_office')) THEN
            UPDATE public.archive_requests SET status='completed',updated_at=clock_timestamp() WHERE id=r.id;
            UPDATE public.archive_request_items SET reservation_active=false,updated_at=clock_timestamp()
                WHERE request_id=r.id AND reservation_active;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('archive_request.completed','archive_request',r.id,a.id,'{}'::jsonb);
        END IF;
            RETURN 'ok';
        END IF;
"""


def _replace(signature, replacements):
    conn = op.get_bind()
    definition = conn.scalar(text("SELECT pg_get_functiondef(CAST(:signature AS regprocedure))"), {"signature": signature})
    for old, new in replacements:
        if definition.count(old) != 1:
            raise RuntimeError("Unexpected grouped processing function: " + signature)
        definition = definition.replace(old, new)
    conn.exec_driver_sql(definition)


def upgrade():
    _replace(PROCESS, [(ACTIONS, NEW_ACTIONS), (AUTO_CLOSE, ""), (ANCHOR, COMPLETE + ANCHOR)])
    _replace(LEDGER, [(ACTIONS, NEW_ACTIONS)])


def downgrade():
    raise RuntimeError("Restore a verified pre-upgrade backup to preserve command history")
