"""Stable short P09 request numbers, independent of internal UUIDs."""
from alembic import op

revision = "0063_request_number"
down_revision = "0062_grouped_complete_empty"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.archive_requests ADD COLUMN request_number bigint;
        WITH numbered AS (
            SELECT id, row_number() OVER (ORDER BY created_at, id) AS number
            FROM public.archive_requests
        )
        UPDATE public.archive_requests r SET request_number=n.number
        FROM numbered n WHERE r.id=n.id;
        ALTER TABLE public.archive_requests ALTER COLUMN request_number SET NOT NULL;
        ALTER TABLE public.archive_requests ALTER COLUMN request_number ADD GENERATED ALWAYS AS IDENTITY;
        ALTER TABLE public.archive_requests ADD CONSTRAINT uq_archive_request_number UNIQUE (request_number);
        ALTER TABLE public.archive_requests ADD CONSTRAINT ck_archive_request_number_positive CHECK (request_number > 0);
        SELECT setval(pg_get_serial_sequence('public.archive_requests','request_number'),
            coalesce((SELECT max(request_number) FROM public.archive_requests),1),
            EXISTS (SELECT 1 FROM public.archive_requests));
        REVOKE ALL ON SEQUENCE public.archive_requests_request_number_seq FROM PUBLIC;
        DO $acl$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='medarchive_runtime') THEN
                REVOKE ALL ON SEQUENCE public.archive_requests_request_number_seq FROM medarchive_runtime;
            END IF;
        END $acl$;
    """)


def downgrade():
    raise RuntimeError("Restore a verified pre-upgrade backup to preserve assigned request numbers")
