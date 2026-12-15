"""P07-06A: validate historical data only after reconciliation."""
from pathlib import Path

from alembic import op

from medarchive.domain.service_calendar_v1 import ORGANIZATION_TIMEZONE

revision = "0071_service_year"
down_revision = "0070_year_guards"
branch_labels = depends_on = None


def upgrade():
    db = op.get_bind()
    db.exec_driver_sql("""LOCK TABLE public.boxes, public.cards, public.box_card_memberships,
                          public.locations, public.domain_events IN ACCESS EXCLUSIVE MODE""")
    # The two phases may run in separate maintenance windows.
    if not db.exec_driver_sql("""
        SELECT count(*)=2 AND public.medarchive_year_limit() =
               extract(year FROM statement_timestamp() AT TIME ZONE $1)::int
        FROM pg_trigger WHERE tgenabled='O'
          AND tgfoid='public.medarchive_guard_service_year()'::regprocedure
          AND (tgrelid,tgname) IN (('public.boxes'::regclass,'trg_boxes_service_year'),
                                   ('public.cards'::regclass,'trg_cards_service_year'))
    """, (ORGANIZATION_TIMEZONE,)).scalar_one():
        raise RuntimeError("Q15 guards missing or calendar mismatch")
    query = Path(__file__).resolve().parents[1] / "sql/0070_preflight.sql"
    issues = db.exec_driver_sql(query.read_text(encoding="utf-8"), (ORGANIZATION_TIMEZONE,)).all()
    if issues:
        raise RuntimeError("Q15 preflight blocked: " + ", ".join(sorted({row.issue for row in issues})))
    db.exec_driver_sql("""ALTER TABLE public.cards DROP CONSTRAINT ck_card_year,
        ADD CONSTRAINT ck_card_year CHECK(service_year BETWEEN 1900 AND 9999) NOT VALID""")
    db.exec_driver_sql("""ALTER TABLE public.boxes DROP CONSTRAINT ck_box_mode,
        ADD CONSTRAINT ck_box_mode CHECK (
            (packing_mode='initial' AND origin_branch_id IS NOT NULL AND service_year IS NOT NULL
              AND service_year BETWEEN 1900 AND 9999) OR (packing_mode='mixed' AND service_year IS NULL)) NOT VALID""")
    db.exec_driver_sql("ALTER TABLE public.cards VALIDATE CONSTRAINT ck_card_year")
    db.exec_driver_sql("ALTER TABLE public.boxes VALIDATE CONSTRAINT ck_box_mode")


def downgrade():
    raise RuntimeError("Restore the verified pre-Q15 backup")
