"""I03 approved dashboard permission."""
from alembic import op

revision = "0024c_dashboard_permission"
down_revision = "0024b_admin_permissions"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.user_permissions DROP CONSTRAINT user_permissions_permission_code_check")
    op.execute("ALTER TABLE public.user_permissions ADD CONSTRAINT user_permissions_permission_code_check CHECK (permission_code IN ('card_correct', 'dashboard_view'))")


def downgrade():
    op.execute("ALTER TABLE public.user_permissions DROP CONSTRAINT user_permissions_permission_code_check")
    op.execute("ALTER TABLE public.user_permissions ADD CONSTRAINT user_permissions_permission_code_check CHECK (permission_code IN ('card_correct'))")
