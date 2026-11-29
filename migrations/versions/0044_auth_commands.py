"""I10 protected credential and authentication writes."""
from alembic import op

revision = "0044_auth_commands"
down_revision = "0043_user_commands"
branch_labels = None
depends_on = None

CREDENTIAL = "public.medarchive_credential(uuid,uuid,text,text,integer)"
AUDIT = "public.medarchive_auth_audit(uuid,text)"
THROTTLE = "public.medarchive_throttle(text,text,text)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_credential(
        p_actor uuid,p_target uuid,p_action text,p_hash text,p_version integer
    ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        u public.users%ROWTYPE;
    BEGIN
        PERFORM pg_advisory_xact_lock(741928363);
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.session_version IS DISTINCT FROM p_version THEN RETURN 'scope'; END IF;
        IF p_action IS NULL OR p_action NOT IN ('reset','change') OR coalesce(p_hash,'')='' THEN RETURN 'invalid'; END IF;
        IF p_action='reset' AND (a.role<>'admin' OR p_target=a.id) THEN RETURN 'scope'; END IF;
        IF p_action='change' AND p_target IS DISTINCT FROM a.id THEN RETURN 'scope'; END IF;
        SELECT * INTO u FROM public.users WHERE id=p_target FOR UPDATE;
        IF NOT FOUND THEN RETURN 'missing'; END IF;
        IF NOT u.is_active THEN RETURN 'inactive'; END IF;
        UPDATE public.users SET password_hash=p_hash,password_change_required=(p_action='reset'),
            session_version=session_version+1 WHERE id=u.id;
        INSERT INTO public.admin_security_audit(event_type,actor_user_id,target_user_id,payload)
            VALUES(CASE WHEN p_action='reset' THEN 'admin.credential_reset' ELSE 'authn.password_changed' END,
                a.id,u.id,CASE WHEN p_action='reset' THEN '{"method":"temporary_password"}'::jsonb ELSE '{}'::jsonb END);
        RETURN 'ok';
    END $fn$
    """)
    op.execute("""
    CREATE FUNCTION public.medarchive_auth_audit(p_actor uuid,p_action text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('login','logout') THEN RETURN 'invalid'; END IF;
        IF NOT EXISTS (SELECT 1 FROM public.users WHERE id=p_actor AND is_active) THEN RETURN 'scope'; END IF;
        INSERT INTO public.admin_security_audit(event_type,actor_user_id,target_user_id,payload)
            VALUES(CASE WHEN p_action='login' THEN 'authn.login_succeeded' ELSE 'authn.logout' END,
                p_actor,p_actor,CASE WHEN p_action='login' THEN '{"method":"password"}'::jsonb ELSE '{}'::jsonb END);
        RETURN 'ok';
    END $fn$
    """)
    op.execute("""
    CREATE FUNCTION public.medarchive_throttle(p_action text,p_ip text,p_identity text)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        bucket text;
        failure_limit integer;
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('failure','clear') OR p_ip IS NULL OR p_identity IS NULL
            OR p_ip !~ '^[0-9a-f]{64}$' OR p_identity !~ '^[0-9a-f]{64}$' OR p_ip=p_identity
            THEN RAISE EXCEPTION 'Invalid throttle command'; END IF;
        IF p_action='clear' THEN
            DELETE FROM public.auth_login_throttles WHERE throttle_key=p_identity;
            RETURN;
        END IF;
        FOREACH bucket IN ARRAY ARRAY[p_ip,p_identity] LOOP
            failure_limit:=CASE WHEN bucket=p_ip THEN 20 ELSE 5 END;
            INSERT INTO public.auth_login_throttles AS t(throttle_key,failed_attempts,window_started_at,blocked_until,updated_at)
                VALUES(bucket,1,now(),NULL,now())
            ON CONFLICT (throttle_key) DO UPDATE SET
                failed_attempts=CASE WHEN t.window_started_at<=now()-interval '15 minutes' THEN 1 ELSE t.failed_attempts+1 END,
                window_started_at=CASE WHEN t.window_started_at<=now()-interval '15 minutes' THEN now() ELSE t.window_started_at END,
                blocked_until=CASE WHEN (CASE WHEN t.window_started_at<=now()-interval '15 minutes' THEN 1 ELSE t.failed_attempts+1 END)>=failure_limit
                    THEN now()+interval '15 minutes' ELSE t.blocked_until END,
                updated_at=now();
        END LOOP;
        DELETE FROM public.auth_login_throttles WHERE updated_at<now()-interval '1 day'
            AND (blocked_until IS NULL OR blocked_until<=now());
    END $fn$
    """)
    for signature in (CREDENTIAL,AUDIT,THROTTLE):
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"""
        DO $grant$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
                GRANT EXECUTE ON FUNCTION {signature} TO medarchive_runtime;
            END IF;
        END $grant$
        """)

def downgrade():
    for signature in (THROTTLE,AUDIT,CREDENTIAL):
        op.execute(f"DROP FUNCTION {signature}")
