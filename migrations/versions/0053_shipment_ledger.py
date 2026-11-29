"""I10 ledger for ordinary shipment commands."""
from alembic import op

revision = "0053_shipment_ledger"
down_revision = "0052_grouped_final_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_shipment_draft_command(p_actor uuid,p_action text,p_ship uuid,p_source uuid,p_target uuid,p_courier uuid,p_boxes uuid[],p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        sid uuid := p_ship;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('create','add','edit','cancel') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'shipment_draft.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('shipment',p_ship,'source',p_source,'target',p_target,'courier',p_courier,'boxes',ARRAY(SELECT x FROM unnest(coalesce(p_boxes,ARRAY[]::uuid[])) x ORDER BY x))::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.shipments s JOIN public.locations l ON l.id=s.from_location_id
                WHERE s.id=(prior.result_envelope->'result_payload'->>'shipment_id')::uuid AND s.request_id IS NULL AND l.is_active AND l.kind=a.role
                AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id)) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.shipment_id INTO code,sid FROM public.medarchive_shipment_draft(p_actor,p_action,p_ship,p_source,p_target,p_courier,p_boxes) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('shipment_id',sid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_shipment_draft_command(uuid,text,uuid,uuid,uuid,uuid,uuid[],uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_shipment_draft_command(uuid,text,uuid,uuid,uuid,uuid,uuid[],uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_shipment_draft(uuid,text,uuid,uuid,uuid,uuid,uuid[]) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_shipment_transport_command(p_actor uuid,p_action text,p_ship uuid,p_box uuid,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        sid uuid := p_ship;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('handover','receive_box','receive') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'shipment_transport.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('shipment',p_ship,'box',p_box)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.shipments s JOIN public.locations l ON l.id=CASE WHEN p_action='handover' THEN s.from_location_id ELSE s.to_location_id END
                WHERE s.id=(prior.result_envelope->'result_payload'->>'shipment_id')::uuid AND s.request_id IS NULL AND l.is_active AND l.kind=a.role
                AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id)) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            code:=public.medarchive_shipment_transport(p_actor,p_action,p_ship,p_box);
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('shipment_id',sid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_shipment_transport_command(uuid,text,uuid,uuid,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_shipment_transport_command(uuid,text,uuid,uuid,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_shipment_transport(uuid,text,uuid,uuid) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_shipment_discrepancy_command(p_actor uuid,p_action text,p_ship uuid,p_box uuid,p_discrepancy uuid,p_reason text,p_event bigint,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'success';
        ts timestamptz;
        sid uuid := p_ship;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL OR p_action IS NULL OR p_action NOT IN ('record','resolve','correct','reconfirm') THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'shipment_discrepancy.'||p_action;
        fingerprint := encode(sha256(convert_to(jsonb_build_object('shipment',p_ship,'box',p_box,'discrepancy',p_discrepancy,'reason',p_reason,'event',p_event)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.shipments s JOIN public.locations l ON l.id=s.to_location_id
                WHERE s.id=(prior.result_envelope->'result_payload'->>'shipment_id')::uuid AND s.request_id IS NULL AND l.is_active AND l.kind=a.role
                AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id)) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            code:=public.medarchive_shipment_discrepancy(p_actor,p_action,p_ship,p_box,p_discrepancy,p_reason,p_event);
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,'result_payload',CASE WHEN code='success' THEN jsonb_build_object('shipment_id',sid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_shipment_discrepancy_command(uuid,text,uuid,uuid,uuid,text,bigint,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_shipment_discrepancy_command(uuid,text,uuid,uuid,uuid,text,bigint,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_shipment_discrepancy(uuid,text,uuid,uuid,uuid,text,bigint) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
