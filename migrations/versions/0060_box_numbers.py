"""Use short sequential display numbers for new boxes (D-17, Branch V8)."""
from alembic import op

revision = "0060_box_numbers"
down_revision = "0059_credential_ledger"
branch_labels = None
depends_on = None

OLD = "'BX-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,16))"
NEW = "'BX-'||nextval('public.medarchive_box_number_seq'::regclass)::text"


def upgrade():
    op.execute("CREATE SEQUENCE public.medarchive_box_number_seq AS bigint")
    op.execute("""
        SELECT setval('public.medarchive_box_number_seq',
            COALESCE((SELECT max(substring(box_number from 4)::bigint)
                      FROM public.boxes
                      WHERE box_number ~ '^BX-[0-9]{1,16}$'), 0) + 1,
            false)
    """)
    op.execute("REVOKE ALL ON SEQUENCE public.medarchive_box_number_seq FROM PUBLIC")
    _replace(OLD, NEW)


def _replace(old, new):
    # Preserve the installed protected function, including its ACL and guards.
    from sqlalchemy import text
    connection = op.get_bind()
    definition = connection.scalar(text(
        "SELECT pg_get_functiondef('public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean)'::regprocedure)"
    ))
    if definition.count(old) != 1:
        raise RuntimeError("Unexpected packing number generator")
    connection.exec_driver_sql(definition.replace(old, new))


def downgrade():
    _replace(NEW, OLD)
    op.execute("DROP SEQUENCE public.medarchive_box_number_seq")
