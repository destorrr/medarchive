"""B05-1 effective receipt invalidation and reclosure."""
from alembic import op
from sqlalchemy import text

revision = "0045_effective_receipt"
down_revision = "0044_auth_commands"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    definition = connection.scalar(text("SELECT pg_get_functiondef('public.medarchive_guard_shipment_update()'::regprocedure)"))
    old = "(OLD.status = 'received' AND NEW.status <> 'received')"
    if old not in definition:
        raise RuntimeError("Unexpected shipment transition guard")
    definition = definition.replace(old, """(OLD.status = 'received' AND NEW.status <> 'received' AND NOT (
        NEW.status = 'in_transit' AND OLD.request_id IS NULL AND EXISTS (
            SELECT 1 FROM public.shipment_boxes sb WHERE sb.shipment_id=OLD.id
            AND public.medarchive_rehearsal_effective_box_receipt(sb.shipment_id,sb.box_id) IS NULL
        )))""")
    op.execute(definition)
    # The shipment header is a current projection. Preserve its previous
    # closing actor/time in the reopening event before clearing the pair.
    definition = connection.scalar(text("SELECT pg_get_functiondef('public.medarchive_guard_transition_metadata()'::regprocedure)"))
    old = """OLD.received_by IS NOT NULL AND (
                NEW.received_by IS DISTINCT FROM OLD.received_by
                OR NEW.received_at IS DISTINCT FROM OLD.received_at
            )"""
    if old not in definition:
        raise RuntimeError("Unexpected receipt metadata guard")
    definition = definition.replace(old, old + """ AND NOT (
                OLD.status='received' AND NEW.status='in_transit'
                AND NEW.request_id IS NULL AND NEW.received_by IS NULL
                AND NEW.received_at IS NULL AND EXISTS (
                    SELECT 1 FROM public.shipment_boxes sb WHERE sb.shipment_id=OLD.id
                    AND public.medarchive_rehearsal_effective_box_receipt(sb.shipment_id,sb.box_id) IS NULL
                ) AND EXISTS (
                    SELECT 1 FROM public.domain_events ev
                    WHERE ev.aggregate_type='shipment' AND ev.aggregate_id=OLD.id
                    AND ev.event_type='shipment.reopened'
                    AND ev.payload->>'previous_received_by'=OLD.received_by::text
                    AND (ev.payload->>'previous_received_at')::timestamptz=OLD.received_at
                    AND ev.id=(SELECT max(e.id) FROM public.domain_events e
                        WHERE e.aggregate_type='shipment' AND e.aggregate_id=OLD.id)
                )
            )""")
    op.execute(definition)
    op.execute("ALTER FUNCTION public.medarchive_guard_transition_metadata() SECURITY DEFINER")
    op.execute("ALTER FUNCTION public.medarchive_guard_transition_metadata() SET search_path TO pg_catalog,public,pg_temp")
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_guard_transition_metadata() FROM PUBLIC")
    op.execute("""CREATE OR REPLACE FUNCTION public.medarchive_guard_receipt_invalidation()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $body$
        DECLARE r record; c record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'Receipt invalidation history is immutable' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.shipments WHERE id=NEW.shipment_id FOR UPDATE;
            SELECT * INTO r FROM public.domain_events WHERE id=NEW.receipt_event_id;
            SELECT * INTO c FROM public.domain_events WHERE id=NEW.correction_event_id;
            IF r.id IS NULL OR c.id IS NULL
               OR r.event_type IS DISTINCT FROM 'shipment.box_received'
               OR c.event_type IS DISTINCT FROM 'shipment.box_receipt_corrected'
               OR r.correction_of_event_id IS NOT NULL
               OR c.correction_of_event_id IS DISTINCT FROM r.id
               OR r.aggregate_type IS DISTINCT FROM 'shipment'
               OR c.aggregate_type IS DISTINCT FROM 'shipment'
               OR r.aggregate_id IS DISTINCT FROM NEW.shipment_id
               OR c.aggregate_id IS DISTINCT FROM NEW.shipment_id
               OR r.payload->>'box_id' IS DISTINCT FROM NEW.box_id::text
               OR c.payload->>'box_id' IS DISTINCT FROM NEW.box_id::text
               OR r.payload->>'shipment_id' IS DISTINCT FROM NEW.shipment_id::text
               OR c.payload->>'shipment_id' IS DISTINCT FROM NEW.shipment_id::text
               OR c.payload->'original_event_id' IS DISTINCT FROM to_jsonb(r.id)
               OR r.payload->'version' IS DISTINCT FROM '1'::jsonb
               OR c.payload->'version' IS DISTINCT FROM '1'::jsonb
               OR r.actor_user_id IS NULL OR c.actor_user_id IS NULL
               OR c.occurred_at < r.occurred_at OR NEW.invalidated_at < c.occurred_at
               OR NOT EXISTS (
                   SELECT 1 FROM public.shipments s
                   JOIN public.locations src ON src.id=s.from_location_id
                   JOIN public.locations dst ON dst.id=s.to_location_id
                   JOIN public.shipment_boxes sb ON sb.shipment_id=s.id
                   WHERE s.id=NEW.shipment_id AND sb.box_id=NEW.box_id
                   AND s.handed_over_at IS NOT NULL
                   AND src.kind IN ('branch','central_office') AND dst.kind='archive'
                   AND sb.received_at IS NOT NULL AND (sb.received_by=r.actor_user_id OR EXISTS (SELECT 1 FROM public.box_receipt_invalidations i WHERE i.shipment_id=NEW.shipment_id AND i.box_id=NEW.box_id AND i.invalidated_at<=r.occurred_at))
               ) THEN
                RAISE EXCEPTION 'Invalid receipt correction evidence' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END
        $body$
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION public.medarchive_shipment_discrepancy(
        p_actor uuid,p_action text,p_ship uuid,p_box uuid,p_discrepancy uuid,p_reason text,p_event bigint
    ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        sh public.shipments%ROWTYPE;
        src public.locations%ROWTYPE;
        dst public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        m public.shipment_boxes%ROWTYPE;
        d public.shipment_discrepancies%ROWTYPE;
        e public.domain_events%ROWTYPE;
        correction_id bigint;
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('record','resolve','correct','reconfirm') THEN RETURN 'action'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'archive' THEN RETURN 'scope'; END IF;
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship FOR UPDATE;
        IF NOT FOUND OR sh.request_id IS NOT NULL OR sh.status NOT IN ('in_transit','received')
            OR (p_action='record' AND sh.status<>'in_transit') THEN RETURN 'shipment'; END IF;
        PERFORM 1 FROM public.locations WHERE id IN (sh.from_location_id,sh.to_location_id) ORDER BY id FOR UPDATE;
        SELECT * INTO src FROM public.locations WHERE id=sh.from_location_id;
        SELECT * INTO dst FROM public.locations WHERE id=sh.to_location_id;
        IF NOT src.is_active OR NOT dst.is_active OR src.kind NOT IN ('branch','central_office') OR dst.kind<>'archive'
            THEN RETURN 'route'; END IF;
        IF p_action='resolve' THEN
            SELECT * INTO d FROM public.shipment_discrepancies WHERE id=p_discrepancy AND shipment_id=sh.id FOR UPDATE;
            IF NOT FOUND THEN RETURN 'discrepancy'; END IF;
            IF d.kind='missing_box' AND NOT EXISTS (SELECT 1 FROM public.shipment_boxes
                WHERE shipment_id=sh.id AND box_id=d.expected_box_id AND public.medarchive_rehearsal_effective_box_receipt(sh.id,box_id) IS NOT NULL)
                THEN RETURN 'missing'; END IF;
            IF NOT EXISTS (SELECT 1 FROM public.domain_events WHERE aggregate_id=sh.id
                AND event_type='shipment.discrepancy_resolved' AND payload->>'discrepancy_id'=d.id::text)
            THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.discrepancy_resolved','shipment',sh.id,a.id,jsonb_build_object('discrepancy_id',d.id));
            END IF;
            IF sh.status='in_transit' AND NOT EXISTS (
                SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND public.medarchive_rehearsal_effective_box_receipt(sh.id,box_id) IS NULL)
                AND NOT EXISTS (SELECT 1 FROM public.shipment_cards WHERE shipment_id=sh.id)
                AND NOT EXISTS (SELECT 1 FROM public.shipment_discrepancies x WHERE x.shipment_id=sh.id AND NOT EXISTS (
                    SELECT 1 FROM public.domain_events y WHERE y.aggregate_id=sh.id
                    AND y.event_type='shipment.discrepancy_resolved' AND y.payload->>'discrepancy_id'=x.id::text))
            THEN
                UPDATE public.shipments SET status='received',received_by=a.id,received_at=clock_timestamp() WHERE id=sh.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.received','shipment',sh.id,a.id,jsonb_build_object('to_location_id',dst.id));
            END IF;
            RETURN 'ok';
        END IF;
        SELECT * INTO m FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box FOR UPDATE;
        IF p_action='record' THEN
            IF p_reason='missing_box' THEN
                IF m.box_id IS NULL OR m.received_at IS NOT NULL THEN RETURN 'missing'; END IF;
                INSERT INTO public.shipment_discrepancies(shipment_id,kind,expected_box_id,recorded_by)
                VALUES(sh.id,p_reason,p_box,a.id);
            ELSIF p_reason='extra_box' THEN
                IF m.box_id IS NOT NULL OR (p_box IS NOT NULL AND NOT EXISTS(SELECT 1 FROM public.boxes WHERE id=p_box))
                    THEN RETURN 'extra'; END IF;
                INSERT INTO public.shipment_discrepancies(shipment_id,kind,observed_box_id,recorded_by)
                VALUES(sh.id,p_reason,p_box,a.id);
            ELSE RETURN 'reason';
            END IF;
            RETURN 'ok';
        END IF;
        SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
        IF NOT FOUND OR m.box_id IS NULL OR m.received_at IS NULL THEN RETURN 'receipt'; END IF;
        SELECT * INTO e FROM public.domain_events WHERE aggregate_type='shipment' AND aggregate_id=sh.id
            AND event_type IN ('shipment.box_received','shipment.box_receipt_corrected')
            AND payload->>'box_id'=p_box::text ORDER BY id DESC LIMIT 1;
        IF p_action='correct' THEN
            IF p_reason IS NULL OR p_reason NOT IN ('wrong_box','erroneous_confirmation') THEN RETURN 'reason'; END IF;
            IF e.id IS NULL OR e.id IS DISTINCT FROM p_event OR e.event_type<>'shipment.box_received'
                OR e.correction_of_event_id IS NOT NULL OR e.actor_user_id IS NULL OR e.occurred_at IS NULL
                OR e.payload->'version' IS DISTINCT FROM '1'::jsonb
                OR e.payload->>'shipment_id' IS DISTINCT FROM sh.id::text
                OR EXISTS (SELECT 1 FROM public.domain_events WHERE correction_of_event_id=p_event
                    AND event_type='shipment.box_receipt_corrected') THEN RETURN 'original'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,correction_of_event_id,occurred_at,payload)
            VALUES('shipment.box_receipt_corrected','shipment',sh.id,a.id,p_event,clock_timestamp(),
                jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',p_box,'original_event_id',p_event,'reason_code',p_reason)) RETURNING id INTO correction_id;
            INSERT INTO public.box_receipt_invalidations(receipt_event_id,correction_event_id,shipment_id,box_id,invalidated_by)
            VALUES(p_event,correction_id,sh.id,p_box,a.id);
            IF sh.status='received' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                VALUES('shipment.reopened','shipment',sh.id,a.id,clock_timestamp(),
                    jsonb_build_object('previous_received_by',sh.received_by,'previous_received_at',sh.received_at,
                        'correction_event_id',correction_id));
                UPDATE public.shipments SET status='in_transit',received_by=NULL,received_at=NULL WHERE id=sh.id;
            END IF;
        ELSE
            IF b.current_location_id IS DISTINCT FROM dst.id OR b.current_shipment_id IS NOT NULL THEN RETURN 'box'; END IF;
            IF e.id IS NULL OR e.event_type<>'shipment.box_receipt_corrected' THEN RETURN 'original'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            VALUES('shipment.box_received','shipment',sh.id,a.id,clock_timestamp(),jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',p_box));
            IF sh.status='in_transit' AND NOT EXISTS (SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND public.medarchive_rehearsal_effective_box_receipt(sh.id,box_id) IS NULL)
                AND NOT EXISTS (SELECT 1 FROM public.shipment_discrepancies x WHERE x.shipment_id=sh.id AND NOT EXISTS (SELECT 1 FROM public.domain_events y WHERE y.aggregate_id=sh.id AND y.event_type='shipment.discrepancy_resolved' AND y.payload->>'discrepancy_id'=x.id::text)) THEN
                UPDATE public.shipments SET status='received',received_by=a.id,received_at=clock_timestamp() WHERE id=sh.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.received','shipment',sh.id,a.id,jsonb_build_object('to_location_id',dst.id));
            END IF;
        END IF;
        RETURN 'ok';
    END $fn$
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION public.medarchive_shipment_transport(
        p_actor uuid,p_action text,p_ship uuid,p_box uuid
    ) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        sh public.shipments%ROWTYPE;
        src public.locations%ROWTYPE;
        dst public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        courier public.couriers%ROWTYPE;
        bid uuid;
        cid uuid;
        ids uuid[];
        all_cards uuid[] := ARRAY[]::uuid[];
        selected_box_ids uuid[];
        ts timestamptz := clock_timestamp();
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('handover','receive_box','receive')
            THEN RETURN 'action'; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN 'actor'; END IF;
        SELECT * INTO sh FROM public.shipments WHERE id=p_ship FOR UPDATE;
        IF NOT FOUND OR sh.request_id IS NOT NULL THEN RETURN 'shipment'; END IF;
        PERFORM 1 FROM public.locations WHERE id IN (sh.from_location_id,sh.to_location_id) ORDER BY id FOR UPDATE;
        SELECT * INTO src FROM public.locations WHERE id=sh.from_location_id;
        SELECT * INTO dst FROM public.locations WHERE id=sh.to_location_id;
        IF src.id IS NULL OR dst.id IS NULL OR NOT src.is_active OR NOT dst.is_active
            THEN RETURN 'location'; END IF;
        IF src.kind NOT IN ('branch','central_office') OR dst.kind<>'archive'
            THEN RETURN 'route'; END IF;
        IF p_action='handover' THEN
            IF sh.status<>'draft' THEN RETURN 'draft'; END IF;
            IF sh.issued_by<>a.id THEN RETURN 'author'; END IF;
            IF a.role<>src.kind OR (src.kind='branch' AND a.branch_id IS DISTINCT FROM src.branch_id)
                THEN RETURN 'scope'; END IF;
            SELECT * INTO courier FROM public.couriers WHERE id=sh.courier_id FOR UPDATE;
            IF NOT FOUND THEN RETURN 'courier'; END IF;
        ELSE
            IF a.role<>'archive' THEN RETURN 'scope'; END IF;
            IF sh.status NOT IN ('in_transit','received') OR (p_action='receive' AND sh.status<>'in_transit')
                THEN RETURN 'shipment'; END IF;
        END IF;
        PERFORM public.medarchive_validate_target_manifest(sh.id);
        IF p_action='receive_box' AND NOT EXISTS (
            SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box)
            THEN RETURN 'manifest'; END IF;
        IF p_action='receive_box' AND EXISTS (
            SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND box_id=p_box AND received_at IS NOT NULL)
            THEN RETURN 'ok'; END IF;
        IF p_action<>'handover' AND sh.status<>'in_transit' THEN RETURN 'shipment'; END IF;
        SELECT array_agg(sb.box_id ORDER BY sb.box_id) INTO selected_box_ids FROM public.shipment_boxes sb
            WHERE sb.shipment_id=sh.id AND (p_action<>'receive_box' OR sb.box_id=p_box)
            AND (p_action='handover' OR sb.received_at IS NULL);
        -- Validate the entire selected cargo before making any changes.
        FOREACH bid IN ARRAY coalesce(selected_box_ids,ARRAY[]::uuid[]) LOOP
            SELECT * INTO b FROM public.boxes WHERE id=bid FOR UPDATE;
            IF NOT FOUND THEN RETURN 'box'; END IF;
            IF p_action='handover' THEN
                IF b.status<>'active' OR b.current_location_id IS DISTINCT FROM src.id OR b.current_shipment_id IS NOT NULL
                    THEN RETURN 'box'; END IF;
                IF EXISTS (SELECT 1 FROM public.box_placements WHERE box_id=bid AND removed_at IS NULL)
                    THEN RETURN 'shelf'; END IF;
            ELSE
                IF b.current_shipment_id IS DISTINCT FROM sh.id OR b.current_location_id IS NOT NULL
                    THEN RETURN 'box'; END IF;
            END IF;
            PERFORM 1 FROM public.box_cycles WHERE box_id=bid AND ended_at IS NULL FOR UPDATE;
            PERFORM c.id FROM public.cards c JOIN public.box_card_memberships m ON m.card_id=c.id
                JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
                WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL
                ORDER BY c.id FOR UPDATE OF c;
            IF NOT FOUND THEN RETURN 'empty'; END IF;
            SELECT array_agg(c.id ORDER BY c.id) INTO ids FROM public.cards c
                JOIN public.box_card_memberships m ON m.card_id=c.id JOIN public.box_cycles bc ON bc.id=m.box_cycle_id
                WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL;
            IF p_action='handover' THEN
                IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=ANY(ids) AND (
                    c.status<>'active' OR c.custody_status<>'available' OR c.current_location_id IS DISTINCT FROM src.id
                    OR c.current_shipment_id IS NOT NULL
                    OR EXISTS (SELECT 1 FROM public.archive_request_items i WHERE i.card_id=c.id AND i.reservation_active)
                    OR EXISTS (SELECT 1 FROM public.card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
                    OR EXISTS (SELECT 1 FROM public.card_placements cp WHERE cp.card_id=c.id AND cp.removed_at IS NULL)))
                    THEN RETURN 'card'; END IF;
            ELSE
                IF EXISTS (SELECT 1 FROM public.cards c WHERE c.id=ANY(ids) AND
                    (c.current_shipment_id IS DISTINCT FROM sh.id OR c.current_location_id IS NOT NULL))
                    THEN RETURN 'card'; END IF;
            END IF;
            all_cards:=all_cards||ids;
        END LOOP;
        IF p_action='handover' THEN
            UPDATE public.boxes SET current_location_id=NULL,current_shipment_id=sh.id,updated_at=ts WHERE id=ANY(selected_box_ids);
            UPDATE public.cards SET current_location_id=NULL,current_shipment_id=sh.id,updated_at=ts WHERE id=ANY(all_cards);
            UPDATE public.shipments SET status='in_transit',handed_over_at=ts WHERE id=sh.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.handed_over','shipment',sh.id,a.id,jsonb_build_object(
                    'courier_full_name',courier.full_name,'courier_id',courier.id,'boxes',selected_box_ids,
                    'boxed_cards',all_cards,'standalone_cards','[]'::jsonb));
        END IF;
        FOREACH bid IN ARRAY coalesce(selected_box_ids,ARRAY[]::uuid[]) LOOP
            SELECT array_agg(m.card_id ORDER BY m.card_id) INTO ids FROM public.box_card_memberships m
                JOIN public.box_cycles bc ON bc.id=m.box_cycle_id WHERE bc.box_id=bid AND bc.ended_at IS NULL AND m.removed_at IS NULL;
            IF p_action='handover' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('box.shipment_handed_over','box',bid,a.id,jsonb_build_object('shipment_id',sh.id,'from_location_id',src.id,'to_location_id',dst.id));
                FOREACH cid IN ARRAY ids LOOP
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('card.shipment_handed_over','card',cid,a.id,jsonb_build_object('shipment_id',sh.id,'box_id',bid,'from_location_id',src.id,'to_location_id',dst.id));
                END LOOP;
            ELSE
                UPDATE public.boxes SET current_location_id=dst.id,current_shipment_id=NULL,updated_at=ts WHERE id=bid;
                UPDATE public.cards SET current_location_id=dst.id,current_shipment_id=NULL,updated_at=ts WHERE id=ANY(ids);
                UPDATE public.shipment_boxes SET received_at=ts,received_by=a.id WHERE shipment_id=sh.id AND box_id=bid;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('shipment.box_received','shipment',sh.id,a.id,jsonb_build_object('version',1,'shipment_id',sh.id,'box_id',bid)),
                          ('box.shipment_received','box',bid,a.id,jsonb_build_object('shipment_id',sh.id,'to_location_id',dst.id));
                FOREACH cid IN ARRAY ids LOOP
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('card.shipment_received','card',cid,a.id,jsonb_build_object('shipment_id',sh.id,'to_location_id',dst.id));
                END LOOP;
            END IF;
        END LOOP;
        IF p_action<>'handover' AND NOT EXISTS (
            SELECT 1 FROM public.shipment_boxes WHERE shipment_id=sh.id AND public.medarchive_rehearsal_effective_box_receipt(sh.id,box_id) IS NULL)
            AND NOT EXISTS (SELECT 1 FROM public.shipment_discrepancies d WHERE d.shipment_id=sh.id AND NOT EXISTS (
                SELECT 1 FROM public.domain_events e WHERE e.aggregate_id=d.shipment_id
                AND e.event_type='shipment.discrepancy_resolved' AND e.payload->>'discrepancy_id'=d.id::text))
        THEN
            UPDATE public.shipments SET status='received',received_by=a.id,received_at=ts WHERE id=sh.id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('shipment.received','shipment',sh.id,a.id,jsonb_build_object('to_location_id',dst.id));
        END IF;
        RETURN 'ok';
    END $fn$
    """)


def downgrade():
    raise RuntimeError("Effective receipt history requires verified pre-upgrade restore")
