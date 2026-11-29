"""I10 administrative command ledger."""
from alembic import op

revision = "0057_admin_ledger"
down_revision = "0056_card_command_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_directory_command(p_actor uuid,p_kind text,p_action text,p_id uuid,p_first text,p_second text,p_active boolean,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        rc text;
        oid uuid;
        outcome jsonb;
        ts timestamptz;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN RETURN jsonb_build_object('result_code','scope'); END IF;
        fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_kind,p_action,p_id,p_first,p_second,p_active)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF NOT EXISTS (SELECT 1 FROM public.users WHERE id=p_actor AND is_active AND role='admin') THEN rc:='scope';
        ELSIF prior.command_id IS NOT NULL THEN
            IF prior.actor_user_id=p_actor AND prior.command_type='directory' AND prior.input_hash=fingerprint THEN RETURN prior.result_envelope; END IF;
            rc:='idempotency_key_reused';
        ELSE
            SELECT d.result_code,d.object_id INTO rc,oid FROM public.medarchive_directory(p_actor,p_kind,p_action,p_id,p_first,p_second,p_active) d;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN rc='ok' THEN 'success' ELSE rc END,'result_version',1,'result_payload',jsonb_build_object('object_id',oid),'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF rc='ok' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'directory',fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_directory_command(uuid,text,text,uuid,text,text,boolean,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_directory_command(uuid,text,text,uuid,text,text,boolean,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_directory(uuid,text,text,uuid,text,text,boolean) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_user_admin_command(p_actor uuid,p_action text,p_target uuid,p_username text,p_name text,p_role text,p_branch uuid,p_hash text,p_active boolean,p_confirmed boolean,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        rc text;
        oid uuid;
        outcome jsonb;
        ts timestamptz;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN RETURN jsonb_build_object('result_code','scope'); END IF;
        fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_action,p_target,p_username,p_name,p_role,p_branch,p_hash,p_active,p_confirmed)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF NOT EXISTS (SELECT 1 FROM public.users WHERE id=p_actor AND is_active AND role='admin') THEN rc:='scope';
        ELSIF prior.command_id IS NOT NULL THEN
            IF prior.actor_user_id=p_actor AND prior.command_type='user_admin' AND prior.input_hash=fingerprint THEN RETURN prior.result_envelope; END IF;
            rc:='idempotency_key_reused';
        ELSE
            SELECT d.result_code,d.user_id INTO rc,oid FROM public.medarchive_user_admin(p_actor,p_action,p_target,p_username,p_name,p_role,p_branch,p_hash,p_active,p_confirmed) d;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN rc='ok' THEN 'success' ELSE rc END,'result_version',1,'result_payload',jsonb_build_object('user_id',oid),'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF rc='ok' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'user_admin',fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_user_admin_command(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_user_admin_command(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_user_admin(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_set_permission_command(p_actor uuid,p_target uuid,p_code text,p_enabled boolean,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        rc text;
        oid uuid;
        outcome jsonb;
        ts timestamptz;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN RETURN jsonb_build_object('result_code','scope'); END IF;
        fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_target,p_code,p_enabled)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF NOT EXISTS (SELECT 1 FROM public.users WHERE id=p_actor AND is_active AND role='admin') THEN rc:='scope';
        ELSIF prior.command_id IS NOT NULL THEN
            IF prior.actor_user_id=p_actor AND prior.command_type='set_permission' AND prior.input_hash=fingerprint THEN RETURN prior.result_envelope; END IF;
            rc:='idempotency_key_reused';
        ELSE
            rc:=public.medarchive_set_permission(p_actor,p_target,p_code,p_enabled);
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN rc='ok' THEN 'success' ELSE rc END,'result_version',1,'result_payload',jsonb_build_object('target_id',p_target),'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF rc='ok' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'set_permission',fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_set_permission_command(uuid,uuid,text,boolean,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_set_permission_command(uuid,uuid,text,boolean,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_set_permission(uuid,uuid,text,boolean) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
