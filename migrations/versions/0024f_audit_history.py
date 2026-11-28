"""I03 preserve historical administrative audit events."""
from alembic import op

revision = "0024f_audit_history"
down_revision = "0024e_admin_audit"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.admin_security_audit ADD COLUMN legacy_event_id bigint UNIQUE")
    op.execute("""
        INSERT INTO public.admin_security_audit
            (event_type, aggregate_type, aggregate_id, actor_user_id,
             occurred_at, payload, legacy_event_id)
        SELECT event_type, aggregate_type, aggregate_id, actor_user_id,
               occurred_at, payload, id
        FROM public.domain_events
        WHERE event_type LIKE 'admin.%'
    """)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM public.domain_events d
                LEFT JOIN public.admin_security_audit a ON a.legacy_event_id = d.id
                WHERE d.event_type LIKE 'admin.%'
                  AND (a.id IS NULL OR
                       ROW(a.event_type, a.aggregate_type, a.aggregate_id,
                           a.actor_user_id, a.occurred_at, a.payload)
                       IS DISTINCT FROM
                       ROW(d.event_type, d.aggregate_type, d.aggregate_id,
                           d.actor_user_id, d.occurred_at, d.payload))
            ) THEN
                RAISE EXCEPTION 'Administrative audit history copy mismatch';
            END IF;
        END $$;
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.admin_security_audit WHERE legacy_event_id IS NOT NULL)
            THEN RAISE EXCEPTION 'Downgrade would lose audit history provenance'; END IF;
        END $$;
    """)
    op.execute("ALTER TABLE public.admin_security_audit DROP COLUMN legacy_event_id")
