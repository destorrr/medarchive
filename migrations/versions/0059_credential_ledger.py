"""I10 credential commands through the existing command ledger."""
from alembic import op

revision = "0059_credential_ledger"
down_revision = "0058_runtime_acl"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_credential_command(
        p_actor uuid,p_target uuid,p_action text,p_hash text,p_version integer,
        p_command uuid,p_correlation uuid
    ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        rc text;
        outcome jsonb;
        ts timestamptz;
    BEGIN
        IF p_actor IS NULL OR p_target IS NULL OR p_command IS NULL OR p_correlation IS NULL
            THEN RETURN jsonb_build_object('result_code','scope'); END IF;
        PERFORM pg_advisory_xact_lock(741928363);
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        fingerprint:=encode(sha256(convert_to(jsonb_build_array(p_target,p_action,p_hash,p_version)::text,'UTF8')),'hex');
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF NOT EXISTS (SELECT 1 FROM public.users WHERE id=p_actor AND is_active
            AND session_version=p_version AND (p_action='change' AND id=p_target OR p_action='reset' AND role='admin' AND id<>p_target))
            THEN rc:='scope';
        ELSIF prior.command_id IS NOT NULL THEN
            IF prior.actor_user_id=p_actor AND prior.command_type='credential' AND prior.input_hash=fingerprint
                THEN RETURN prior.result_envelope; END IF;
            rc:='idempotency_key_reused';
        ELSE
            rc:=public.medarchive_credential(p_actor,p_target,p_action,p_hash,p_version);
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN rc='ok' THEN 'success' ELSE rc END,
            'result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,
            'correlation_id',p_correlation,'completed_at',ts);
        IF rc='ok' THEN
            INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'credential',fingerprint,outcome,ts);
        END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_credential_command(uuid,uuid,text,text,integer,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_credential_command(uuid,uuid,text,text,integer,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_credential(uuid,uuid,text,text,integer) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
