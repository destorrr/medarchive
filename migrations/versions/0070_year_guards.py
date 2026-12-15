"""P07-06A: protect new writes without touching invalid legacy rows."""
from alembic import op
from sqlalchemy import text

from medarchive.domain.service_calendar_v1 import ORGANIZATION_TIMEZONE

revision = "0070_year_guards"
down_revision = "0069_box_logistics"
branch_labels = depends_on = None


def patch(db, name, old, new):
    # CREATE OR REPLACE retains the original signature, owner and grants.
    body = db.execute(text("""
        SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='public'::regnamespace
        AND proname=:name AND proowner=current_user::regrole AND prosecdef
        AND 'search_path=pg_catalog, public, pg_temp'=ANY(proconfig)
    """), {"name": "medarchive_" + name}).scalar_one()
    if body.count(old) != 1:
        raise RuntimeError(f"Unexpected definition: {name}")
    db.exec_driver_sql(body.replace(old, new))


def upgrade():
    db = op.get_bind()
    db.exec_driver_sql("LOCK TABLE public.boxes, public.cards IN ACCESS EXCLUSIVE MODE")
    db.exec_driver_sql(f"""
        CREATE FUNCTION public.medarchive_year_limit(at_time timestamptz DEFAULT statement_timestamp())
        RETURNS integer LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog,pg_temp AS $$
            SELECT extract(year FROM at_time AT TIME ZONE '{ORGANIZATION_TIMEZONE}')::integer
        $$
    """)
    db.exec_driver_sql("REVOKE ALL ON FUNCTION public.medarchive_year_limit(timestamptz) FROM PUBLIC")
    db.exec_driver_sql("""
        CREATE FUNCTION public.medarchive_guard_service_year() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
            IF TG_TABLE_NAME='boxes' THEN
                IF TG_OP='UPDATE' AND NEW.service_year IS NOT DISTINCT FROM OLD.service_year
                   AND NEW.packing_mode IS NOT DISTINCT FROM OLD.packing_mode THEN RETURN NEW; END IF;
                IF NEW.packing_mode='mixed' AND NEW.service_year IS NULL THEN RETURN NEW; END IF;
            ELSIF TG_OP='UPDATE' AND NEW.service_year IS NOT DISTINCT FROM OLD.service_year THEN
                RETURN NEW;
            END IF;
            IF NEW.service_year IS NULL OR NEW.service_year NOT BETWEEN 1900 AND public.medarchive_year_limit()
            THEN RAISE EXCEPTION 'Invalid service year' USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END $$
    """)
    db.exec_driver_sql("REVOKE ALL ON FUNCTION public.medarchive_guard_service_year() FROM PUBLIC")
    for table, fields in (("cards", "service_year"), ("boxes", "service_year, packing_mode")):
        db.exec_driver_sql(f"""
            CREATE TRIGGER trg_{table}_service_year BEFORE INSERT OR UPDATE OF {fields} ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION public.medarchive_guard_service_year()
        """)

    # Pack runs after the envelope replay. Check the other two commands after
    # their existing ACL and replay paths as well, including pre-0070 results.
    patch(db, "pack", "p_year NOT BETWEEN 1 AND 9999",
          "p_year NOT BETWEEN 1900 AND public.medarchive_year_limit()")
    replay = "IF prior.command_id IS NOT NULL THEN RETURN prior.result_envelope; END IF;"
    patch(db, "box_year_command", replay, replay + """
    IF p_year NOT BETWEEN 1900 AND public.medarchive_year_limit()
        THEN RETURN rejection || jsonb_build_object('result_code','invalid'); END IF;""")
    marker = "IF EXISTS (SELECT FROM public.shipment_boxes sb"
    patch(db, "register_card_command", marker, """
    IF b.service_year IS NULL OR b.service_year NOT BETWEEN 1900 AND public.medarchive_year_limit()
        THEN RETURN rejection || jsonb_build_object('result_code','year'); END IF;
    """ + marker)


def downgrade():
    raise RuntimeError("Restore the verified pre-Q15 backup")
