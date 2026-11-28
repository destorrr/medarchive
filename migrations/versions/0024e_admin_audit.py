"""I03 administrative audit aggregate references."""
from alembic import op

revision = "0024e_admin_audit"
down_revision = "0024d_password_reset"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.admin_security_audit ALTER COLUMN actor_user_id DROP NOT NULL, ALTER COLUMN target_user_id DROP NOT NULL")
    op.execute("ALTER TABLE public.admin_security_audit ADD COLUMN aggregate_type text NOT NULL DEFAULT 'user', ADD COLUMN aggregate_id uuid")
    op.execute("ALTER TABLE public.admin_security_audit ADD CONSTRAINT ck_admin_audit_target CHECK (target_user_id IS NOT NULL OR aggregate_id IS NOT NULL)")


def downgrade():
    op.execute("ALTER TABLE public.admin_security_audit ALTER COLUMN actor_user_id SET NOT NULL, ALTER COLUMN target_user_id SET NOT NULL")
    op.execute("ALTER TABLE public.admin_security_audit DROP CONSTRAINT ck_admin_audit_target, DROP COLUMN aggregate_id, DROP COLUMN aggregate_type")
