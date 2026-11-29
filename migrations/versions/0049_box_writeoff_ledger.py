"""I10 protected empty-box writeoff and first versioned command ledger."""
from alembic import op

revision = "0049_box_writeoff_ledger"
down_revision = "0048_writeoff_retry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE public.command_ledger (
        command_id uuid PRIMARY KEY,
        correlation_id uuid NOT NULL,
        actor_user_id uuid NOT NULL REFERENCES public.users(id),
        command_type text NOT NULL,
        input_hash text NOT NULL,
        result_envelope jsonb NOT NULL,
        completed_at timestamptz NOT NULL
    )
    """)
    op.execute("REVOKE ALL ON public.command_ledger FROM PUBLIC")
    op.execute("""
    CREATE FUNCTION public.medarchive_box_writeoff(
        p_actor uuid,p_box uuid,p_command uuid,p_correlation uuid
    ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        b public.boxes%ROWTYPE;
        l public.locations%ROWTYPE;
        cy public.box_cycles%ROWTYPE;
        prior public.command_ledger%ROWTYPE;
        fingerprint text;
        outcome jsonb;
        ts timestamptz;
        code text := 'success';
    BEGIN
        IF p_actor IS NULL OR p_box IS NULL OR p_command IS NULL OR p_correlation IS NULL
            THEN RETURN jsonb_build_object('result_code','validation_error','result_version',1,'result_payload','{}'::jsonb,'command_id',p_command,'correlation_id',p_correlation,'completed_at',clock_timestamp()); END IF;
        fingerprint:=encode(sha256(convert_to(jsonb_build_object('box_id',p_box)::text,'UTF8')),'hex');
        PERFORM pg_advisory_xact_lock(hashtextextended(p_command::text,0));
        SELECT * INTO prior FROM public.command_ledger WHERE command_id=p_command;
        IF FOUND AND (prior.actor_user_id<>p_actor OR prior.command_type<>'box_write_off' OR prior.input_hash<>fingerprint)
            THEN code:='idempotency_key_reused'; END IF;
        IF code='success' THEN
            SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT a.is_active THEN code:='forbidden'; END IF;
        END IF;
        IF code='success' THEN
            SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
            IF NOT FOUND THEN code:='not_found';
            ELSE
                SELECT * INTO l FROM public.locations WHERE id=b.current_location_id FOR UPDATE;
                IF NOT FOUND OR NOT l.is_active OR (a.role<>'admin' AND (a.role<>l.kind OR (l.kind='branch' AND a.branch_id IS DISTINCT FROM l.branch_id)))
                    THEN code:='forbidden'; END IF;
            END IF;
        END IF;
        IF code='success' AND prior.command_id IS NOT NULL THEN RETURN prior.result_envelope; END IF;
        IF code='success' THEN
            IF b.status<>'active' OR b.current_shipment_id IS NOT NULL
                OR EXISTS (SELECT 1 FROM public.shipment_boxes sb JOIN public.shipments sh ON sh.id=sb.shipment_id
                    WHERE sb.box_id=b.id AND sh.status IN ('draft','in_transit','partially_received','exception') AND sb.received_at IS NULL)
                OR EXISTS (SELECT 1 FROM public.box_card_memberships m JOIN public.box_cycles c ON c.id=m.box_cycle_id WHERE c.box_id=b.id AND m.removed_at IS NULL)
                OR EXISTS (SELECT 1 FROM public.box_placements p WHERE p.box_id=b.id AND p.removed_at IS NULL)
                THEN code:='invalid_state'; END IF;
        END IF;
        ts:=clock_timestamp();
        IF code='success' THEN
            SELECT * INTO cy FROM public.box_cycles WHERE box_id=b.id AND ended_at IS NULL FOR UPDATE;
            IF FOUND THEN
                UPDATE public.box_cycles SET ended_at=ts,ended_by=a.id WHERE id=cy.id;
            END IF;
            UPDATE public.boxes SET status='written_off',updated_at=ts WHERE id=b.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('box.written_off','box',b.id,a.id,jsonb_build_object('box_number',b.box_number,'location_id',l.id,'cycle_id',cy.id,'cycle_number',cy.cycle_number,'command_id',p_command,'correlation_id',p_correlation));
        END IF;
        outcome:=jsonb_build_object('result_code',code,'result_version',1,
            'result_payload',CASE WHEN code='success' THEN jsonb_build_object('box_id',p_box,'status','written_off') ELSE '{}'::jsonb END,
            'command_id',p_command,'correlation_id',p_correlation,'completed_at',ts);
        IF code='success' THEN
            INSERT INTO public.command_ledger VALUES(p_command,p_correlation,p_actor,'box_write_off',fingerprint,outcome,ts);
        END IF;
        RETURN outcome;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_box_writeoff(uuid,uuid,uuid,uuid) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            REVOKE ALL ON public.command_ledger FROM medarchive_runtime;
            GRANT EXECUTE ON FUNCTION public.medarchive_box_writeoff(uuid,uuid,uuid,uuid) TO medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Command ledger history requires verified pre-upgrade restore")
