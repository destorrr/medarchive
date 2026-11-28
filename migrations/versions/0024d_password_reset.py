"""I03 mandatory password change after reset."""
from alembic import op
import sqlalchemy as sa

revision = "0024d_password_reset"
down_revision = "0024c_dashboard_permission"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("users", sa.Column("password_change_required", sa.Boolean(), nullable=False, server_default=sa.false()))

def downgrade():
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM users WHERE password_change_required) THEN RAISE EXCEPTION 'Pending password changes'; END IF; END $$")
    op.drop_column("users", "password_change_required")
