"""I10 protected archive box placement, movement and removal."""
from alembic import op

revision = "0040_storage_commands"
down_revision = "0039_grouped_cancel"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_storage(uuid,text,uuid[],uuid)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_storage(
        p_actor uuid,p_action text,p_boxes uuid[],p_shelf uuid
    ) RETURNS TABLE(result_code text,placement_ids uuid[])
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        b public.boxes%ROWTYPE;
        l public.locations%ROWTYPE;
        sh public.archive_shelves%ROWTYPE;
        p public.box_placements%ROWTYPE;
        bid uuid;
        pid uuid;
        old_shelf uuid;
        output_ids uuid[] := ARRAY[]::uuid[];
    BEGIN
        IF p_action IS NULL OR p_action NOT IN ('place','move','remove') OR p_boxes IS NULL
            OR cardinality(p_boxes)=0 OR cardinality(p_boxes)<>(SELECT count(DISTINCT x) FROM unnest(p_boxes) x)
            THEN RETURN QUERY SELECT 'selection'::text,NULL::uuid[]; RETURN; END IF;
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'archive'
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid[]; RETURN; END IF;
        PERFORM id FROM public.boxes WHERE id=ANY(p_boxes) ORDER BY id FOR UPDATE;
        SELECT * INTO l FROM public.locations WHERE kind='archive' AND is_active FOR UPDATE;
        IF NOT FOUND THEN RETURN QUERY SELECT 'location'::text,NULL::uuid[]; RETURN; END IF;
        IF p_action<>'remove' THEN
            SELECT * INTO sh FROM public.archive_shelves WHERE id=p_shelf AND is_active FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'shelf'::text,NULL::uuid[]; RETURN; END IF;
        END IF;
        FOR bid IN SELECT x FROM unnest(p_boxes) x ORDER BY x LOOP
            SELECT * INTO b FROM public.boxes WHERE id=bid;
            IF NOT FOUND OR b.status<>'active' OR b.current_location_id IS DISTINCT FROM l.id OR b.current_shipment_id IS NOT NULL
                THEN RETURN QUERY SELECT 'box'::text,NULL::uuid[]; RETURN; END IF;
            SELECT * INTO p FROM public.box_placements bp WHERE bp.box_id=bid AND bp.removed_at IS NULL FOR UPDATE;
            IF p_action='place' AND p.id IS NOT NULL THEN RETURN QUERY SELECT 'placed'::text,NULL::uuid[]; RETURN; END IF;
            IF p_action<>'place' AND p.id IS NULL THEN RETURN QUERY SELECT 'unplaced'::text,NULL::uuid[]; RETURN; END IF;
            IF p_action='move' AND p.shelf_id=p_shelf THEN RETURN QUERY SELECT 'same'::text,NULL::uuid[]; RETURN; END IF;
            IF p_action='remove' THEN
                IF EXISTS (SELECT 1 FROM public.box_cycles bc WHERE bc.box_id=bid AND bc.ended_at IS NULL)
                    THEN RETURN QUERY SELECT 'nonempty'::text,NULL::uuid[]; RETURN; END IF;
            ELSE
                PERFORM c.id FROM public.cards c JOIN public.box_card_memberships bm ON bm.card_id=c.id
                    JOIN public.box_cycles bc ON bc.id=bm.box_cycle_id
                    WHERE bc.box_id=bid AND bc.ended_at IS NULL AND bm.removed_at IS NULL ORDER BY c.id FOR UPDATE OF c;
                IF EXISTS (SELECT 1 FROM public.archive_request_items i JOIN public.box_card_memberships bm ON bm.card_id=i.card_id
                    JOIN public.box_cycles bc ON bc.id=bm.box_cycle_id
                    WHERE bc.box_id=bid AND bc.ended_at IS NULL AND bm.removed_at IS NULL AND i.reservation_active)
                    THEN RETURN QUERY SELECT 'reserved'::text,NULL::uuid[]; RETURN; END IF;
            END IF;
        END LOOP;
        FOR bid IN SELECT x FROM unnest(p_boxes) x ORDER BY x LOOP
            SELECT * INTO p FROM public.box_placements bp WHERE bp.box_id=bid AND bp.removed_at IS NULL;
            old_shelf:=p.shelf_id;
            IF p_action<>'place' THEN
                UPDATE public.box_placements SET removed_at=clock_timestamp(),removed_by=a.id WHERE id=p.id;
            END IF;
            IF p_action='remove' THEN
                pid:=p.id;
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                    VALUES('box.removed_from_archive_shelf','box',bid,a.id,jsonb_build_object('shelf_id',old_shelf,'placement_id',pid));
            ELSE
                INSERT INTO public.box_placements(box_id,shelf_id,placed_by) VALUES(bid,p_shelf,a.id) RETURNING id INTO pid;
                IF p_action='place' THEN
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('box.placed_in_archive','box',bid,a.id,jsonb_build_object('shelf_id',p_shelf,'placement_id',pid));
                ELSE
                    INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                        VALUES('box.moved_in_archive','box',bid,a.id,jsonb_build_object('from_shelf_id',old_shelf,'to_shelf_id',p_shelf,'placement_id',pid));
                END IF;
            END IF;
            output_ids:=array_append(output_ids,pid);
        END LOOP;
        RETURN QUERY SELECT 'ok'::text,output_ids;
    END $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_storage(uuid,text,uuid[],uuid) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
