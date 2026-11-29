"""B06-5 retire direct individual-card placement writes on target schema."""
from alembic import op

revision = "0047_retire_card_placement"
down_revision = "0046_placement_correct"
branch_labels = None
depends_on = None


def upgrade():
    # Preserve historical rows and read compatibility; no data conversion.
    op.execute("""
        CREATE FUNCTION public.medarchive_retired_card_placement()
        RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $fn$
        BEGIN
            RAISE EXCEPTION 'Individual card placement is retired' USING ERRCODE='23514';
        END $fn$
    """)
    op.execute("""CREATE TRIGGER trg_retired_card_placement
        BEFORE INSERT OR UPDATE OR DELETE ON public.card_placements
        FOR EACH ROW EXECUTE FUNCTION public.medarchive_retired_card_placement()""")
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_retired_card_placement() FROM PUBLIC")


def downgrade():
    op.execute("DROP TRIGGER trg_retired_card_placement ON public.card_placements")
    op.execute("DROP FUNCTION public.medarchive_retired_card_placement()")
