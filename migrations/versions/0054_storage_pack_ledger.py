"""I10 ledger for packing and archive storage commands."""
from alembic import op

revision = "0054_storage_pack_ledger"
down_revision = "0053_shipment_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_pack_command(p_actor uuid,p_location uuid,p_box uuid,p_cards uuid[],p_action text,p_preserve boolean,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        bid uuid;
        pids uuid[];
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('create','add','remove') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'pack.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('location',p_location,'box',p_box,'cards',ARRAY(SELECT x FROM unnest(coalesce(p_cards,ARRAY[]::uuid[])) x ORDER BY x),'preserve',p_preserve)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.boxes b JOIN public.locations l ON l.id=b.current_location_id WHERE b.id=(prior.result_envelope->'result_payload'->>'box_id')::uuid AND l.is_active AND l.kind=a.role AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id)) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.box_id INTO code,bid FROM public.medarchive_pack(p_actor,p_location,p_box,p_cards,p_action,p_preserve) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('box_id',bid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_pack_command(uuid,uuid,uuid,uuid[],text,boolean,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_storage_command(p_actor uuid,p_action text,p_boxes uuid[],p_shelf uuid,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        bid uuid;
        pids uuid[];
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('place','move','remove') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'storage.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('boxes',ARRAY(SELECT x FROM unnest(coalesce(p_boxes,ARRAY[]::uuid[])) x ORDER BY x),'shelf',p_shelf)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF a.role='archive' AND NOT EXISTS (SELECT 1 FROM unnest(p_boxes) x LEFT JOIN public.boxes b ON b.id=x LEFT JOIN public.locations l ON l.id=b.current_location_id WHERE l.kind IS DISTINCT FROM 'archive' OR l.is_active IS DISTINCT FROM true) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.placement_ids INTO code,pids FROM public.medarchive_storage(p_actor,p_action,p_boxes,p_shelf) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('placement_ids',pids) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_storage_command(uuid,text,uuid[],uuid,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_storage_command(uuid,text,uuid[],uuid,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_storage(uuid,text,uuid[],uuid) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
