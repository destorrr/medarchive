"""B06-1 protected correction of physical archive placement."""
from alembic import op

revision = "0046_placement_correct"
down_revision = "0045_effective_receipt"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.user_permissions DROP CONSTRAINT user_permissions_permission_code_check")
    op.execute("ALTER TABLE public.user_permissions ADD CONSTRAINT user_permissions_permission_code_check CHECK (permission_code IN ('card_correct','dashboard_view','card_writeoff_execute','placement_correct'))")
    op.execute("""
        CREATE OR REPLACE FUNCTION public.medarchive_set_permission(
            p_actor uuid, p_target uuid, p_code text, p_enabled boolean
        ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
        DECLARE
            actor public.users%ROWTYPE;
            target public.users%ROWTYPE;
            existing boolean;
        BEGIN
            IF p_code IS NULL OR p_code NOT IN ('card_correct','dashboard_view','card_writeoff_execute','placement_correct')
                OR p_enabled IS NULL THEN RETURN 'invalid_code'; END IF;
            IF p_actor IS NULL OR p_actor=p_target THEN RETURN 'self'; END IF;
            PERFORM pg_catalog.pg_advisory_xact_lock(741928363);
            SELECT * INTO actor FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT actor.is_active OR actor.role<>'admin'
                THEN RETURN 'forbidden'; END IF;
            SELECT * INTO target FROM public.users WHERE id=p_target FOR UPDATE;
            IF NOT FOUND THEN RETURN 'missing'; END IF;
            IF NOT target.is_active OR target.role NOT IN ('branch','central_office','archive','admin')
                THEN RETURN 'inactive'; END IF;
            IF p_code='dashboard_view' AND target.role NOT IN ('central_office','archive')
                THEN RETURN 'dashboard_role'; END IF;
            IF p_code IN ('card_writeoff_execute','placement_correct') AND p_enabled AND target.role<>'archive'
                THEN RETURN 'writeoff_role'; END IF;
            SELECT EXISTS(SELECT 1 FROM public.user_permissions
                WHERE user_id=p_target AND permission_code=p_code) INTO existing;
            IF existing=p_enabled THEN RETURN 'ok'; END IF;
            IF p_enabled THEN
                INSERT INTO public.user_permissions(user_id,permission_code,granted_by)
                VALUES(p_target,p_code,p_actor);
            ELSE
                DELETE FROM public.user_permissions WHERE user_id=p_target AND permission_code=p_code;
            END IF;
            INSERT INTO public.admin_security_audit(event_type,actor_user_id,target_user_id,payload)
            VALUES(CASE WHEN p_enabled THEN 'admin.permission_granted' ELSE 'admin.permission_revoked' END,
                p_actor,p_target,pg_catalog.jsonb_build_object('permission_code',p_code));
            UPDATE public.users SET session_version=session_version+1 WHERE id=p_target;
            RETURN 'ok';
        END
        $fn$
    """)
    op.execute("""
    CREATE FUNCTION public.medarchive_correct_placement(
        p_actor uuid,p_box uuid,p_shelf uuid,p_reason text
    ) RETURNS TABLE(result_code text,placement_ids uuid[])
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        p_boxes uuid[] := ARRAY[p_box];
        p_action text := 'move';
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
        IF p_reason IS NULL OR p_reason NOT IN ('wrong_shelf','unrecorded_move') THEN RETURN QUERY SELECT 'reason'::text,NULL::uuid[]; RETURN; END IF;
        PERFORM 1 FROM public.user_permissions WHERE user_id=a.id AND permission_code='placement_correct' FOR UPDATE;
        IF NOT FOUND THEN RETURN QUERY SELECT 'grant'::text,NULL::uuid[]; RETURN; END IF;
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
                    THEN NULL; ELSE RETURN QUERY SELECT 'not_reserved'::text,NULL::uuid[]; RETURN; END IF;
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
                        VALUES('box.placement_corrected','box',bid,a.id,jsonb_build_object('from_shelf_id',old_shelf,'to_shelf_id',p_shelf,'placement_id',pid,'previous_placement_id',p.id,'reason_code',p_reason));
                END IF;
            END IF;
            output_ids:=array_append(output_ids,pid);
        END LOOP;
        RETURN QUERY SELECT 'ok'::text,output_ids;
    END $fn$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.medarchive_correct_placement(uuid,uuid,uuid,text) FROM PUBLIC")
    op.execute("""DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_correct_placement(uuid,uuid,uuid,text) TO medarchive_runtime;
        END IF;
    END $grant$""")


def downgrade():
    raise RuntimeError("Placement correction history requires verified pre-upgrade restore")
