"""I10 ledger for card registration, correction, custody and writeoff."""
from alembic import op

revision = "0056_card_command_ledger"
down_revision = "0055_repack_correct_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_register_card_command(p_actor uuid,p_number text,p_name text,p_birth date,p_phone text,p_source text,p_confirmed boolean,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'pending';
        ts timestamptz;
        rid uuid;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'register_card';
        fingerprint := encode(sha256(convert_to(jsonb_build_object('number',p_number,'name',p_name,'birth',p_birth,'phone',p_phone,'source',p_source,'confirmed',p_confirmed)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='pending' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR (a.role='branch') IS DISTINCT FROM true THEN code:='forbidden'; END IF;
        END IF;
        IF code='pending' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=(prior.result_envelope->'result_payload'->>'card_id')::uuid AND (a.role='admin' OR EXISTS (SELECT 1 FROM public.locations l WHERE l.is_active AND l.kind=a.role AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id) AND (l.id=c.current_location_id OR EXISTS (SELECT 1 FROM public.shipments s WHERE s.id=c.current_shipment_id AND s.status IN ('in_transit','partially_received') AND l.id IN (s.from_location_id,s.to_location_id)))))) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='pending' THEN
            SELECT d.result_code,d.card_id INTO code,rid FROM public.medarchive_register_card(p_actor,p_number,p_name,p_birth,p_phone,p_source,p_confirmed) d;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN code IN ('created','existing') THEN 'success' ELSE code END,'result_version',1,'result_payload',CASE WHEN code IN ('created','existing') THEN jsonb_build_object('card_id',rid,'registration_code',code) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code IN ('created','existing') THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_register_card(uuid,text,text,date,text,text,boolean) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_correct_card_command(p_actor uuid,p_card uuid,p_name text,p_birth date,p_reason text,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'pending';
        ts timestamptz;
        rid uuid;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'correct_card';
        fingerprint := encode(sha256(convert_to(jsonb_build_object('card',p_card,'name',p_name,'birth',p_birth,'reason',p_reason)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='pending' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR (a.role IN ('branch','central_office','archive','admin')) IS DISTINCT FROM true THEN code:='forbidden'; END IF;
        END IF;
        IF code='pending' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=p_card AND (a.role='admin' OR EXISTS (SELECT 1 FROM public.locations l WHERE l.is_active AND l.kind=a.role AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id) AND (l.id=c.current_location_id OR EXISTS (SELECT 1 FROM public.shipments s WHERE s.id=c.current_shipment_id AND s.status IN ('in_transit','partially_received') AND l.id IN (s.from_location_id,s.to_location_id)))))) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='pending' THEN
            code:=public.medarchive_correct_card(p_actor,p_card,p_name,p_birth,p_reason);
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN code='ok' THEN 'success' ELSE code END,'result_version',1,'result_payload',CASE WHEN code='ok' THEN jsonb_build_object('card_id',p_card) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='ok' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_correct_card_command(uuid,uuid,text,date,text,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_correct_card_command(uuid,uuid,text,date,text,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_correct_card(uuid,uuid,text,date,text) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_external_custody_command(p_actor uuid,p_card uuid,p_state text,p_organization text,p_comment text,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'pending';
        ts timestamptz;
        rid uuid;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'external_custody';
        fingerprint := encode(sha256(convert_to(jsonb_build_object('card',p_card,'state',p_state,'organization',p_organization,'comment',p_comment)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='pending' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR (a.role='central_office') IS DISTINCT FROM true THEN code:='forbidden'; END IF;
        END IF;
        IF code='pending' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=p_card AND (a.role='admin' OR EXISTS (SELECT 1 FROM public.locations l WHERE l.is_active AND l.kind=a.role AND (l.kind<>'branch' OR l.branch_id IS NOT DISTINCT FROM a.branch_id) AND (l.id=c.current_location_id OR EXISTS (SELECT 1 FROM public.shipments s WHERE s.id=c.current_shipment_id AND s.status IN ('in_transit','partially_received') AND l.id IN (s.from_location_id,s.to_location_id)))))) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='pending' THEN
            code:=public.medarchive_external_custody(p_actor,p_card,p_state,p_organization,p_comment);
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN code='ok' THEN 'success' ELSE code END,'result_version',1,'result_payload',CASE WHEN code='ok' THEN jsonb_build_object('card_id',p_card) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='ok' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_external_custody_command(uuid,uuid,text,text,text,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_external_custody_command(uuid,uuid,text,text,text,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_external_custody(uuid,uuid,text,text,text) FROM medarchive_runtime;
        END IF;
    END $grant$""")
    op.execute("""
    CREATE FUNCTION public.medarchive_writeoff_command(p_actor uuid,p_action text,p_request uuid,p_card uuid,p_reason text,p_comment text,p_role text,p_command uuid,p_correlation uuid)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        code text := 'pending';
        ts timestamptz;
        rid uuid;
        family text;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        family := 'writeoff.'||coalesce(p_action,'');
        fingerprint := encode(sha256(convert_to(jsonb_build_object('action',p_action,'request',p_request,'card',p_card,'reason',p_reason,'comment',p_comment,'role',p_role)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>family OR prior.input_hash<>fingerprint) THEN code:='idempotency_key_reused'; END IF;
        IF code='pending' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR (a.role=(CASE WHEN p_action='submit' THEN 'central_office' WHEN p_action='restore' THEN 'admin' WHEN p_action='cancel' THEN p_role ELSE 'archive' END)) IS DISTINCT FROM true THEN code:='forbidden'; END IF;
        END IF;
        IF code='pending' AND prior.command_id IS NOT NULL THEN
            IF (p_action='restore' AND a.role='admin') OR EXISTS (SELECT 1 FROM public.card_writeoff_requests w WHERE w.id=(prior.result_envelope->'result_payload'->>'request_id')::uuid AND a.role IN ('central_office','archive')) THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='pending' THEN
            SELECT d.result_code,d.request_id INTO code,rid FROM public.medarchive_writeoff(p_actor,p_action,p_request,p_card,p_reason,p_comment,p_role) d;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',CASE WHEN code='ok' THEN 'success' ELSE code END,'result_version',1,'result_payload',CASE WHEN code='ok' THEN jsonb_build_object('request_id',rid) ELSE '{}'::jsonb END,'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='ok' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,family,fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_writeoff_command(uuid,text,uuid,uuid,text,text,text,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_writeoff_command(uuid,text,uuid,uuid,text,text,text,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_writeoff(uuid,text,uuid,uuid,text,text,text) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
