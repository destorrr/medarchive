"""I10 ledger boundary for P09 archive processing."""
from alembic import op

revision = "0051_grouped_process_ledger"
down_revision = "0050_grouped_draft_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_process_command(
        p_actor uuid,p_action text,p_request uuid,p_item uuid,p_box uuid,p_comment text,
        p_command uuid,p_correlation uuid
    ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL
            OR p_action IS NULL OR p_action NOT IN ('start','remove','restore','not_found') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'grouped_process.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('request_id',p_request,
            'item_id',p_item,'box_id',p_box,'comment',coalesce(p_comment,''))::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint)
            THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.archive_requests WHERE id=p_request AND status IN ('submitted','processing','completed','cancelled'))
                THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            code:=public.medarchive_grouped_process(p_actor,p_action,p_request,p_item,p_box,p_comment);
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,
            'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN
            INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts);
        END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_grouped_process_command(uuid,text,uuid,uuid,uuid,text,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_grouped_process(uuid,text,uuid,uuid,uuid,text) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
