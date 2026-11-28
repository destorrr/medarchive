"""I03 additive user session generation; no workflow cutover."""
from alembic import op
import sqlalchemy as sa

revision = "0024a_admin_sessions"
down_revision = "0024_receipt_invalidation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_version", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_column("users", "session_version")
