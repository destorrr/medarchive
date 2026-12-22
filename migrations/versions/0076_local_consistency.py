"""I11-E03B. Validate 0075 under lock, then localize its deferred checks."""
from pathlib import Path

from alembic import op

revision = "0076_local_consistency"
down_revision = "0075_central_receipt"
branch_labels = depends_on = None
SQL = Path(__file__).resolve().parents[1] / "sql"


def upgrade():
    db = op.get_bind()
    db.exec_driver_sql("""
        LOCK TABLE public.boxes, public.cards, public.box_card_memberships, public.box_cycles
        IN ACCESS EXCLUSIVE MODE
    """)
    # Require the known predicate and all four enabled AFTER ROW constraints.
    # Preserve function OID, owner, ACL, trigger identities and deferral modes.
    source = db.exec_driver_sql("""
        SELECT prosrc FROM pg_proc
        WHERE oid='public.medarchive_assert_box_card_consistency()'::regprocedure
          AND proowner=current_user::regrole AND NOT prosecdef AND provolatile='v'
          AND current_setting('transaction_isolation')='read committed'
    """).scalar_one()
    triggers = db.exec_driver_sql("""
        SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE t.tgfoid='public.medarchive_assert_box_card_consistency()'::regprocedure
          AND c.relnamespace='public'::regnamespace
          AND t.tgname='trg_' || c.relname || '_box_card_consistency'
          AND t.tgtype=29 AND t.tgenabled='O' AND t.tgqual IS NULL AND t.tgattr=''::int2vector
          AND t.tgconstraint<>0 AND t.tgdeferrable AND t.tginitdeferred
    """).scalars().all()
    if sorted(triggers) != ["box_card_memberships", "box_cycles", "boxes", "cards"]:
        raise RuntimeError("0076 requires the four 0075 deferred constraints")
    violations = (SQL / "0076_box_card_violations.sql").read_text().strip()
    expected = "SELECT 1 FROM " + violations.split("FROM ", 1)[1].replace("public.", "")
    original = source.split("IF EXISTS (", 1)[-1].split(") THEN", 1)[0]
    if original.split() != expected.split():
        raise RuntimeError("Unexpected 0075 box/card predicate")
    if db.exec_driver_sql("SELECT count(*) FROM (" + violations + ") broken").scalar_one():
        raise RuntimeError("0076 blocked by inconsistent active box memberships")
    template = (SQL / "0076_consistency.sql").read_text()
    db.exec_driver_sql(template.replace("/* violations */", violations))


def downgrade():
    raise RuntimeError("Restore the verified pre-0076 backup with the matching application.")
