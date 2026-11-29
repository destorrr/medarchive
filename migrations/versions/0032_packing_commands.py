"""I10 protected box creation and packing."""
from alembic import op

revision = "0032_packing_commands"
down_revision = "0031_intake_command"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_pack(p_actor uuid,p_location uuid,p_box uuid,
        p_cards uuid[],p_action text,p_preserve boolean)
    RETURNS TABLE(result_code text,box_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        l public.locations%ROWTYPE;
        b public.boxes%ROWTYPE;
        c public.cards%ROWTYPE;
        cy public.box_cycles%ROWTYPE;
        m public.box_card_memberships%ROWTYPE;
        cid uuid;
        bid uuid;
        ts timestamptz := clock_timestamp();
        n integer;
        err text;
    BEGIN
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active THEN RETURN QUERY SELECT 'actor'::text,NULL::uuid; RETURN; END IF;
        IF p_action IS NULL OR p_action NOT IN ('create','add','remove') OR p_cards IS NULL
          OR (p_action<>'create' AND cardinality(p_cards)<>1)
          OR cardinality(p_cards)<>(SELECT count(DISTINCT x) FROM unnest(p_cards) x)
          THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid; RETURN; END IF;
        IF p_action='create' THEN
            SELECT * INTO l FROM public.locations WHERE id=p_location FOR UPDATE;
        ELSE
            SELECT * INTO b FROM public.boxes WHERE id=p_box FOR UPDATE;
            IF NOT FOUND OR b.status<>'active' OR b.current_location_id IS NULL OR b.current_shipment_id IS NOT NULL
              THEN RETURN QUERY SELECT 'box'::text,NULL::uuid; RETURN; END IF;
            SELECT * INTO l FROM public.locations WHERE id=b.current_location_id FOR UPDATE;
        END IF;
        IF NOT FOUND OR NOT l.is_active THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
        IF a.role<>l.kind OR (l.kind='branch' AND a.branch_id IS DISTINCT FROM l.branch_id)
          THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'create' THEN
            IF EXISTS (SELECT 1 FROM public.box_placements bp WHERE bp.box_id=b.id AND bp.removed_at IS NULL)
              AND NOT (l.kind='archive' AND (p_action='add' OR p_preserve IS TRUE))
              THEN RETURN QUERY SELECT 'shelf'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.shipment_boxes sb JOIN public.shipments sh ON sh.id=sb.shipment_id
                WHERE sb.box_id=b.id AND sh.status IN ('draft','in_transit','partially_received','exception') AND sb.received_at IS NULL)
              THEN RETURN QUERY SELECT 'box_manifest'::text,NULL::uuid; RETURN; END IF;
        END IF;
        FOR cid IN SELECT x FROM unnest(p_cards) x ORDER BY x LOOP
            SELECT * INTO c FROM public.cards WHERE id=cid FOR UPDATE;
            IF NOT FOUND OR c.current_location_id IS DISTINCT FROM l.id OR c.current_shipment_id IS NOT NULL
              OR (p_action<>'remove' AND c.status<>'active')
              THEN RETURN QUERY SELECT 'card'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' AND c.custody_status<>'available'
              THEN RETURN QUERY SELECT 'external'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.card_writeoff_requests WHERE card_id=cid AND status IN ('submitted','processing'))
              THEN RETURN QUERY SELECT 'writeoff'::text,NULL::uuid; RETURN; END IF;
            IF EXISTS (SELECT 1 FROM public.archive_request_items WHERE card_id=cid AND reservation_active)
              THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid; RETURN; END IF;
            IF p_action<>'remove' THEN
                IF EXISTS (SELECT 1 FROM public.box_card_memberships bm JOIN public.box_cycles bc ON bc.id=bm.box_cycle_id
                   WHERE bm.card_id=cid AND bm.removed_at IS NULL AND bc.ended_at IS NULL)
                  THEN RETURN QUERY SELECT 'membership'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.card_placements WHERE card_id=cid AND removed_at IS NULL)
                  THEN RETURN QUERY SELECT 'card_shelf'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments sh ON sh.id=sc.shipment_id
                   WHERE sc.card_id=cid AND sh.status IN ('draft','in_transit','partially_received') AND sc.received_at IS NULL)
                  THEN RETURN QUERY SELECT 'card_manifest'::text,NULL::uuid; RETURN; END IF;
            END IF;
        END LOOP;
        IF p_action='create' THEN
            INSERT INTO public.boxes(box_number,current_location_id,status,created_by)
            VALUES('BX-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,16)),l.id,'active',a.id)
            RETURNING * INTO b;
            INSERT INTO public.box_cycles(box_id,cycle_number,started_by) VALUES(b.id,1,a.id) RETURNING * INTO cy;
        ELSE
            SELECT * INTO cy FROM public.box_cycles bc WHERE bc.box_id=b.id AND bc.ended_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN
                IF p_action='remove' THEN RETURN QUERY SELECT 'cycle'::text,NULL::uuid; RETURN; END IF;
                SELECT coalesce(max(bc.cycle_number),0)+1 INTO n FROM public.box_cycles bc WHERE bc.box_id=b.id;
                INSERT INTO public.box_cycles(box_id,cycle_number,started_by) VALUES(b.id,n,a.id) RETURNING * INTO cy;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.cycle_started','box',b.id,a.id,jsonb_build_object('cycle_id',cy.id,'cycle_number',cy.cycle_number));
            END IF;
        END IF;
        IF p_action='remove' THEN
            SELECT * INTO m FROM public.box_card_memberships bm WHERE bm.box_cycle_id=cy.id
              AND bm.card_id=p_cards[1] AND bm.removed_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'not_member'::text,NULL::uuid; RETURN; END IF;
            UPDATE public.box_card_memberships SET removed_at=ts,removed_by=a.id WHERE id=m.id;
            IF NOT EXISTS (SELECT 1 FROM public.box_card_memberships bm WHERE bm.box_cycle_id=cy.id AND bm.removed_at IS NULL) THEN
                UPDATE public.box_cycles SET ended_at=ts,ended_by=a.id WHERE id=cy.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.cycle_closed','box',b.id,a.id,jsonb_build_object('cycle_id',cy.id,'cycle_number',cy.cycle_number));
            END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('card.removed_from_box','card',p_cards[1],a.id,jsonb_build_object('box_id',b.id,'location_id',l.id));
        ELSE
            IF p_action='create' THEN
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('box.created','box',b.id,a.id,jsonb_build_object('box_number',b.box_number,'location_id',l.id,'initial_card_ids',p_cards));
            END IF;
            FOREACH cid IN ARRAY p_cards LOOP
                INSERT INTO public.box_card_memberships(box_cycle_id,card_id,added_by) VALUES(cy.id,cid,a.id);
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES('card.added_to_box','card',cid,a.id,jsonb_build_object('box_id',b.id,'location_id',l.id));
            END LOOP;
        END IF;
        RETURN QUERY SELECT 'ok'::text,b.id;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
