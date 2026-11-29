"""I10 protected permission grant/revoke command."""
from alembic import op

revision = "0028_permission_command"
down_revision = "0027_bootstrap_command"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_set_permission(uuid, uuid, text, boolean)"


def upgrade():
    op.execute("""
        CREATE FUNCTION public.medarchive_set_permission(
            p_actor uuid, p_target uuid, p_code text, p_enabled boolean
        ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
        DECLARE
            actor public.users%ROWTYPE;
            target public.users%ROWTYPE;
            existing boolean;
        BEGIN
            IF p_code IS NULL OR p_code NOT IN ('card_correct','dashboard_view','card_writeoff_execute')
                OR p_enabled IS NULL THEN RETURN 'invalid_code'; END IF;
            IF p_actor IS NULL OR p_actor=p_target THEN RETURN 'self'; END IF;
            PERFORM pg_catalog.pg_advisory_xact_lock(741928363);
            SELECT * INTO actor FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT actor.is_active OR actor.role<>'admin'
                THEN RETURN 'forbidden'; END IF;
            SELECT * INTO target FROM public.users WHERE id=p_target FOR UPDATE;
            IF NOT FOUND THEN RETURN 'missing'; END IF;
            IF NOT target.is_active OR target.role NOT IN ('branch','central_office','archive','admin')
                THEN RETURN 'inactive'; END IF;
            IF p_code='dashboard_view' AND target.role NOT IN ('central_office','archive')
                THEN RETURN 'dashboard_role'; END IF;
            IF p_code='card_writeoff_execute' AND p_enabled AND target.role<>'archive'
                THEN RETURN 'writeoff_role'; END IF;
            SELECT EXISTS(SELECT 1 FROM public.user_permissions
                WHERE user_id=p_target AND permission_code=p_code) INTO existing;
            IF existing=p_enabled THEN RETURN 'ok'; END IF;
            IF p_enabled THEN
                INSERT INTO public.user_permissions(user_id,permission_code,granted_by)
                VALUES(p_target,p_code,p_actor);
            ELSE
                DELETE FROM public.user_permissions WHERE user_id=p_target AND permission_code=p_code;
            END IF;
            INSERT INTO public.admin_security_audit(event_type,actor_user_id,target_user_id,payload)
            VALUES(CASE WHEN p_enabled THEN 'admin.permission_granted' ELSE 'admin.permission_revoked' END,
                p_actor,p_target,pg_catalog.jsonb_build_object('permission_code',p_code));
            UPDATE public.users SET session_version=session_version+1 WHERE id=p_target;
            RETURN 'ok';
        END
        $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
        DO $grant$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
                GRANT EXECUTE ON FUNCTION public.medarchive_set_permission(uuid, uuid, text, boolean) TO medarchive_runtime;
            END IF;
        END
        $grant$
    """)


def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
