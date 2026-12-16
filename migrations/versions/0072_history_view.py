"""P07-07A. Object history grants and immutable attribution for new events."""

from alembic import op
from sqlalchemy import text

revision = "0072_history_view"
down_revision = "0071_service_year"


def amend(name, replacements):
    # Preserve function owner, search_path and private ACL of the protected helpers.
    definition = (
        op.get_bind()
        .execute(
            text("""
        SELECT pg_get_functiondef(oid) FROM pg_proc
        WHERE pronamespace='public'::regnamespace AND proname=:name
    """),
            {"name": name},
        )
        .scalar_one()
    )
    for old, new in replacements:
        if definition.count(old) != 1:
            raise RuntimeError(f"Unexpected definition of {name}")
        definition = definition.replace(old, new)
    op.get_bind().exec_driver_sql(definition)


def upgrade():
    op.execute("ALTER TABLE public.user_permissions DROP CONSTRAINT user_permissions_permission_code_check")
    op.execute("""
        ALTER TABLE public.user_permissions ADD CONSTRAINT user_permissions_permission_code_check
        CHECK (permission_code IN ('card_correct','dashboard_view','card_writeoff_execute',
                                   'placement_correct','history_view'))
    """)
    bump = "UPDATE public.users SET session_version=session_version+1 WHERE id=p_target;"
    amend(
        "medarchive_set_permission",
        [
            (
                "'placement_correct')\n                OR p_enabled",
                "'placement_correct','history_view')\n                OR p_enabled",
            ),
            (
                "IF p_code='dashboard_view'",
                """IF p_code='history_view' AND target.role='admin'
                THEN RETURN 'invalid_code'; END IF;
            IF p_code='dashboard_view'""",
            ),
            (bump, f"IF p_code <> 'history_view' THEN {bump} END IF;"),
        ],
    )
    update = "UPDATE public.users SET full_name=fname,role=p_role"
    amend(
        "medarchive_user_admin",
        [
            (
                update,
                """
            IF p_role IS DISTINCT FROM u.role OR p_branch IS DISTINCT FROM u.branch_id THEN
                DELETE FROM public.user_permissions AS up WHERE up.user_id=uid AND up.permission_code='history_view';
                IF FOUND THEN
                    INSERT INTO public.admin_security_audit(event_type,actor_user_id,target_user_id,payload)
                    VALUES('admin.permission_revoked',a.id,uid,jsonb_build_object('permission_code','history_view'));
                END IF;
            END IF;
            """
                + update,
            )
        ],
    )
    op.execute("""
        CREATE FUNCTION public.medarchive_history_actor() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $fn$
        DECLARE snapshot jsonb;
        BEGIN
            SELECT jsonb_build_object('name',u.full_name,'branch',u.branch_id,
                'unit',CASE WHEN u.role='branch' THEN b.name
                            WHEN u.role='admin' THEN 'Администрация'
                            ELSE l.name END)
            INTO snapshot FROM public.users u LEFT JOIN public.branches b ON b.id=u.branch_id
            LEFT JOIN public.locations l ON l.kind=u.role AND u.role IN ('archive','central_office')
            WHERE u.id=NEW.actor_user_id;
            NEW.payload := NEW.payload || jsonb_build_object('history_actor',snapshot);
            RETURN NEW;
        END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_history_actor() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER history_actor BEFORE INSERT ON public.domain_events
        FOR EACH ROW WHEN (NEW.aggregate_type IN ('card','box','shipment','archive_request','card_writeoff_request'))
        EXECUTE FUNCTION public.medarchive_history_actor()
    """)
    op.execute("""CREATE INDEX history_page ON public.domain_events
                  (aggregate_type,aggregate_id,occurred_at DESC,id DESC)""")


def downgrade():
    raise RuntimeError("Restore a verified backup to roll back history access")
