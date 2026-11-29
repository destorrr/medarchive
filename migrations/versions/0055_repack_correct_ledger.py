"""I10 protected archive regroup and placement correction ledger."""
from alembic import op

revision = "0055_repack_correct_ledger"
down_revision = "0054_storage_pack_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_repack_command(
        p_actor uuid,p_source uuid,p_target uuid,p_cards uuid[],p_command uuid,p_correlation uuid
    ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        loc uuid;
        target_id uuid := p_target;
        cid uuid;
        rc text;
        fingerprint text;
        outcome jsonb;
        ts timestamptz;
    BEGIN
        IF p_actor IS NULL OR p_source IS NULL OR p_command IS NULL OR p_correlation IS NULL
            OR p_cards IS NULL OR cardinality(p_cards)=0 OR cardinality(p_cards)<>(SELECT count(DISTINCT x) FROM unnest(p_cards) x)
            OR p_source=p_target THEN
            RAISE EXCEPTION 'Invalid regroup selection' USING ERRCODE='P0001';
        END IF;
        fingerprint:=encode(sha256(convert_to(jsonb_build_object('source',p_source,'target',p_target,
            'cards',ARRAY(SELECT x FROM unnest(p_cards) x ORDER BY x))::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>'repack' OR prior.input_hash<>fingerprint)
            THEN RAISE EXCEPTION 'Command key conflict' USING ERRCODE='P0001'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN RAISE EXCEPTION 'Regroup forbidden' USING ERRCODE='P0001'; END IF;
        IF prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.boxes b JOIN public.locations l ON l.id=b.current_location_id
                WHERE b.id=(prior.result_envelope->'result_payload'->>'target_box_id')::uuid AND l.kind='archive' AND l.is_active)
                THEN RETURN prior.result_envelope; END IF;
            RAISE EXCEPTION 'Regroup replay forbidden' USING ERRCODE='P0001';
        END IF;
        PERFORM id FROM public.boxes WHERE id IN (p_source,p_target) ORDER BY id FOR UPDATE;
        SELECT b.current_location_id INTO loc FROM public.boxes b JOIN public.locations l ON l.id=b.current_location_id
            WHERE b.id=p_source AND b.status='active' AND b.current_shipment_id IS NULL AND l.kind='archive' AND l.is_active;
        IF NOT FOUND THEN RAISE EXCEPTION 'Source unavailable' USING ERRCODE='P0001'; END IF;
        IF p_target IS NULL THEN
            SELECT d.result_code,d.box_id INTO rc,target_id FROM public.medarchive_pack(p_actor,loc,NULL,ARRAY[]::uuid[],'create',false) d;
            IF rc<>'ok' THEN RAISE EXCEPTION 'Target unavailable' USING ERRCODE='P0001'; END IF;
        ELSIF NOT EXISTS (SELECT 1 FROM public.boxes WHERE id=p_target AND status='active' AND current_location_id=loc AND current_shipment_id IS NULL) THEN
            RAISE EXCEPTION 'Target unavailable' USING ERRCODE='P0001';
        END IF;
        FOR cid IN SELECT x FROM unnest(p_cards) x ORDER BY x LOOP
            SELECT d.result_code INTO rc FROM public.medarchive_pack(p_actor,NULL,p_source,ARRAY[cid],'remove',true) d;
            IF rc<>'ok' THEN RAISE EXCEPTION 'Source card unavailable' USING ERRCODE='P0001'; END IF;
            SELECT d.result_code INTO rc FROM public.medarchive_pack(p_actor,NULL,target_id,ARRAY[cid],'add',false) d;
            IF rc<>'ok' THEN RAISE EXCEPTION 'Target card unavailable' USING ERRCODE='P0001'; END IF;
        END LOOP;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code','success','result_version',1,'result_payload',jsonb_build_object('target_box_id',target_id),
            'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'repack',fingerprint,outcome,ts);
        RETURN outcome;
    END $fn$
    """)
    op.execute("""
    CREATE FUNCTION public.medarchive_correct_placement_command(
        p_actor uuid,p_box uuid,p_shelf uuid,p_reason text,p_command uuid,p_correlation uuid
    ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        code text := 'success';
        pids uuid[];
        outcome jsonb;
        ts timestamptz;
    BEGIN
        IF p_actor IS NULL OR p_command IS NULL OR p_correlation IS NULL THEN
            RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp());
        END IF;
        fingerprint:=encode(sha256(convert_to(jsonb_build_object('box',p_box,'shelf',p_shelf,'reason',p_reason)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>'correct_placement' OR prior.input_hash<>fingerprint)
            THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN
            IF EXISTS (SELECT 1 FROM public.boxes b JOIN public.locations l ON l.id=b.current_location_id WHERE b.id=p_box AND l.kind='archive' AND l.is_active)
                THEN RETURN prior.result_envelope; END IF;
            code:='forbidden';
        END IF;
        IF code='success' THEN
            SELECT d.result_code,d.placement_ids INTO code,pids FROM public.medarchive_correct_placement(p_actor,p_box,p_shelf,p_reason) d;
            IF code='ok' THEN code:='success'; END IF;
        END IF;
        ts:=clock_timestamp();
        outcome:=jsonb_build_object('result_code',code,'result_version',1,
            'result_payload',CASE WHEN code='success' THEN jsonb_build_object('placement_ids',pids) ELSE '{}'::jsonb END,
            'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'correct_placement',fingerprint,outcome,ts); END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_repack_command(uuid,uuid,uuid,uuid[],uuid,uuid) FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_correct_placement_command(uuid,uuid,uuid,text,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_repack_command(uuid,uuid,uuid,uuid[],uuid,uuid) TO medarchive_runtime;
            GRANT EXECUTE ON FUNCTION public.medarchive_correct_placement_command(uuid,uuid,uuid,text,uuid,uuid) TO medarchive_runtime;
            REVOKE EXECUTE ON FUNCTION public.medarchive_correct_placement(uuid,uuid,uuid,text) FROM medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
