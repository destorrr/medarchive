"""I10 final runtime table privilege boundary."""
from alembic import op

revision = "0058_runtime_acl"
down_revision = "0057_admin_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    DO $acl$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT USAGE ON SCHEMA public TO medarchive_runtime;
            REVOKE CREATE ON SCHEMA public FROM medarchive_runtime;
            REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
                ON ALL TABLES IN SCHEMA public FROM medarchive_runtime, PUBLIC;
            GRANT SELECT ON ALL TABLES IN SCHEMA public TO medarchive_runtime;
            REVOKE ALL ON public.command_ledger FROM medarchive_runtime, PUBLIC;
            REVOKE ALL ON public.alembic_version FROM medarchive_runtime;
            REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM medarchive_runtime, PUBLIC;
        END IF;
    END $acl$
    """)


def downgrade():
    raise RuntimeError("Runtime ACL cutover requires verified pre-upgrade restore")
