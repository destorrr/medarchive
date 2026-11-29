"""I10 ledger boundary for P09 draft create/edit/submit."""
from alembic import op

revision = "0050_grouped_draft_ledger"
down_revision = "0049_box_writeoff_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_grouped_draft_command(
        p_actor uuid,p_action text,p_request uuid,p_cards uuid[],
        p_command uuid,p_correlation uuid
    ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        rid uuid;
        ts timestamptz;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL
            OR p_action IS NULL OR p_action NOT IN ('create','edit','submit') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'grouped_draft.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('request_id',p_request,
            'card_ids',ARRAY(SELECT x FROM unnest(coalesce(p_cards,ARRAY[]::uuid[])) x ORDER BY x))::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint)
            THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR a.role<>'central_office' THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            rid := (prior.result_envelope->'result_payload'->>'request_id')::uuid;
            IF EXISTS (SELECT 1 FROM public.archive_requests WHERE id=rid AND requested_by=p_actor)
                THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.request_id INTO code,rid
                FROM public.medarchive_grouped_draft(p_actor,p_action,p_request,p_cards) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,
            'result_payload',CASE WHEN code='success' THEN jsonb_build_object('request_id',rid) ELSE '{}'::jsonb END,
            'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN
            INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts);
        END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_grouped_draft_command(uuid,text,uuid,uuid[],uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_grouped_draft_command(uuid,text,uuid,uuid[],uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_grouped_draft(uuid,text,uuid,uuid[]) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
