"""I08 explicit card writeoff permission and terminal card status."""
from alembic import op

revision = "0026_card_writeoff"
down_revision = "0025_workflow_cutover"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.user_permissions DROP CONSTRAINT user_permissions_permission_code_check")
    op.execute("ALTER TABLE public.user_permissions ADD CONSTRAINT user_permissions_permission_code_check CHECK (permission_code IN ('card_correct', 'dashboard_view', 'card_writeoff_execute'))")
    op.execute("ALTER TABLE public.cards DROP CONSTRAINT cards_status_check")
    op.execute("ALTER TABLE public.cards ADD CONSTRAINT cards_status_check CHECK (status IN ('active', 'inactive', 'under_review', 'written_off'))")


def downgrade():
    # Do not erase grants or writeoff facts to make a downgrade possible.
    op.execute("ALTER TABLE public.cards DROP CONSTRAINT cards_status_check")
    op.execute("ALTER TABLE public.cards ADD CONSTRAINT cards_status_check CHECK (status IN ('active', 'inactive', 'under_review'))")
    op.execute("ALTER TABLE public.user_permissions DROP CONSTRAINT user_permissions_permission_code_check")
    op.execute("ALTER TABLE public.user_permissions ADD CONSTRAINT user_permissions_permission_code_check CHECK (permission_code IN ('card_correct', 'dashboard_view'))")
