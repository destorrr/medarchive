"""I10 protected singleton bootstrap command."""
from alembic import op

revision = "0027_bootstrap_command"
down_revision = "0026_card_writeoff"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION public.medarchive_ensure_system_locations()
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
        BEGIN
            PERFORM pg_catalog.pg_advisory_xact_lock(741928362);
            INSERT INTO public.locations(kind, branch_id, name, is_active)
            SELECT v.kind, NULL, v.name, true
            FROM (VALUES ('central_office', 'Центральный офис'),
                         ('archive', 'Архив')) AS v(kind,name)
            WHERE NOT EXISTS (SELECT 1 FROM public.locations l WHERE l.kind=v.kind)
            ON CONFLICT DO NOTHING;
        END
        $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_ensure_system_locations() FROM PUBLIC")
    op.execute("""
        DO $grant$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
                GRANT EXECUTE ON FUNCTION public.medarchive_ensure_system_locations() TO medarchive_runtime;
            END IF;
        END
        $grant$
    """)


def downgrade():
    op.execute("DROP FUNCTION public.medarchive_ensure_system_locations()")
