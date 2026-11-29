"""Active E4 workflow cutover revision.

Retained-data clearance is enforced by the transactional installer.
No lossless downgrade is claimed after target workflow facts are written.
"""
from alembic import op
from medarchive.adapters.postgresql.target_grouped_cutover import (
    install_grouped_request_constraints_sync,
)

revision = "0025_workflow_cutover"
down_revision = "0024i_archive_repack"
branch_labels = None
depends_on = None


def upgrade() -> None:
    install_grouped_request_constraints_sync(op.get_bind())


def downgrade() -> None:
    raise RuntimeError(
        "Workflow cutover requires verified pre-upgrade restore and matching application; "
        "in-place downgrade is not supported"
    )
