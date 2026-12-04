"""Protected administration of singleton archive and central office locations."""
from alembic import op

revision = "0067_system_units"
down_revision = "0066_strict_shelf_section"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION public.medarchive_directory(
        p_actor uuid,p_kind text,p_action text,p_id uuid,p_first text,p_second text,p_active boolean
    ) RETURNS TABLE(result_code text,object_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        b public.branches%ROWTYPE;
        l public.locations%ROWTYPE;
        c public.couriers%ROWTYPE;
        sh public.archive_shelves%ROWTYPE;
        sec public.archive_sections%ROWTYPE;
        oid uuid := p_id;
        first_text text := btrim(coalesce(p_first,''));
        second_text text := btrim(coalesce(p_second,''));
        before_data jsonb;
        after_data jsonb;
        event_name text;
        aggregate_name text;
        event_data jsonb;
    BEGIN
        SELECT * INTO a FROM public.users WHERE id=p_actor FOR UPDATE;
        IF NOT FOUND OR NOT a.is_active OR a.role<>'admin'
            THEN RETURN QUERY SELECT 'scope'::text,NULL::uuid; RETURN; END IF;
        IF p_kind IS NULL OR p_kind NOT IN ('branch','courier','shelf','section','system_unit')
            OR p_action IS NULL OR p_action NOT IN ('create','update','active')
            OR (p_action='active' AND p_active IS NULL)
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'active' AND (first_text='' OR (p_kind IN ('branch','shelf') AND second_text=''))
            THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
        IF p_kind IN ('section','shelf') THEN PERFORM pg_advisory_xact_lock(741928365); END IF;
        IF p_kind='branch' THEN
            aggregate_name:='branch';
            IF p_action='create' THEN
                INSERT INTO public.branches(code,name,is_active) VALUES(first_text,second_text,true) RETURNING id INTO oid;
                INSERT INTO public.locations(kind,branch_id,name,is_active) VALUES('branch',oid,second_text,true);
                event_name:='admin.branch_created'; event_data:=jsonb_build_object('code',first_text,'name',second_text);
            ELSE
                SELECT * INTO b FROM public.branches WHERE id=oid FOR UPDATE;
                IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
                SELECT * INTO l FROM public.locations WHERE kind='branch' AND branch_id=oid FOR UPDATE;
                IF NOT FOUND THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
                IF p_action='update' THEN
                    before_data:=jsonb_build_object('code',b.code,'name',b.name);
                    UPDATE public.branches SET code=first_text,name=second_text WHERE id=oid;
                    UPDATE public.locations SET name=second_text WHERE id=l.id;
                    event_name:='admin.branch_updated'; event_data:=jsonb_build_object('before',before_data,'after',jsonb_build_object('code',first_text,'name',second_text));
                ELSE
                    IF NOT p_active THEN
                        IF EXISTS (SELECT 1 FROM public.users WHERE branch_id=oid AND is_active)
                            THEN RETURN QUERY SELECT 'users'::text,NULL::uuid; RETURN; END IF;
                        IF EXISTS (SELECT 1 FROM public.cards WHERE current_location_id=l.id)
                            OR EXISTS (SELECT 1 FROM public.boxes WHERE current_location_id=l.id AND status='active')
                            THEN RETURN QUERY SELECT 'inventory'::text,NULL::uuid; RETURN; END IF;
                        IF EXISTS (SELECT 1 FROM public.shipments WHERE (from_location_id=l.id OR to_location_id=l.id)
                            AND status IN ('draft','in_transit','exception','partially_received'))
                            THEN RETURN QUERY SELECT 'shipments'::text,NULL::uuid; RETURN; END IF;
                    END IF;
                    UPDATE public.branches SET is_active=p_active WHERE id=oid;
                    UPDATE public.locations SET is_active=p_active WHERE id=l.id;
                    IF b.is_active IS DISTINCT FROM p_active THEN
                        event_name:=CASE WHEN p_active THEN 'admin.branch_activated' ELSE 'admin.branch_deactivated' END;
                        event_data:=jsonb_build_object('code',b.code,'is_active',p_active);
                    END IF;
                END IF;
            END IF;
        ELSIF p_kind='system_unit' THEN
            aggregate_name:='system_unit';
            IF p_action='create' THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
            SELECT * INTO l FROM public.locations WHERE id=oid AND kind IN ('archive','central_office') FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
            IF p_action='update' THEN
                IF length(first_text)>255 THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.locations x WHERE x.id<>oid AND lower(btrim(x.name))=lower(first_text))
                    THEN RETURN QUERY SELECT 'duplicate'::text,NULL::uuid; RETURN; END IF;
                IF l.name IS DISTINCT FROM first_text THEN
                    UPDATE public.locations SET name=first_text WHERE id=oid;
                    event_name:='admin.system_unit_updated';
                    event_data:=jsonb_build_object('before',jsonb_build_object('name',l.name),'after',jsonb_build_object('name',first_text));
                END IF;
            ELSE
                IF NOT p_active THEN
                    IF EXISTS (SELECT 1 FROM public.users WHERE role=l.kind AND is_active)
                        THEN RETURN QUERY SELECT 'users'::text,NULL::uuid; RETURN; END IF;
                    IF EXISTS (SELECT 1 FROM public.cards WHERE current_location_id=oid)
                        OR EXISTS (SELECT 1 FROM public.boxes WHERE current_location_id=oid AND status<>'written_off')
                        THEN RETURN QUERY SELECT 'inventory'::text,NULL::uuid; RETURN; END IF;
                    IF EXISTS (SELECT 1 FROM public.shipments WHERE (from_location_id=oid OR to_location_id=oid)
                        AND status IN ('draft','in_transit','exception','partially_received'))
                        THEN RETURN QUERY SELECT 'shipments'::text,NULL::uuid; RETURN; END IF;
                    IF EXISTS (SELECT 1 FROM public.archive_requests WHERE status NOT IN ('completed','cancelled','not_found'))
                        THEN RETURN QUERY SELECT 'requests'::text,NULL::uuid; RETURN; END IF;
                END IF;
                UPDATE public.locations SET is_active=p_active WHERE id=oid;
                IF l.is_active IS DISTINCT FROM p_active THEN
                    event_name:=CASE WHEN p_active THEN 'admin.system_unit_activated' ELSE 'admin.system_unit_deactivated' END;
                    event_data:=jsonb_build_object('name',l.name,'is_active',p_active);
                END IF;
            END IF;
        ELSIF p_kind='courier' THEN
            aggregate_name:='courier';
            IF p_action<>'active' THEN
                first_text:=btrim(regexp_replace(first_text,'[[:space:]]+',' ','g'));
                IF first_text='' OR length(first_text)>255 THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
                PERFORM pg_advisory_xact_lock(741928364);
                IF EXISTS (SELECT 1 FROM public.couriers x WHERE x.id IS DISTINCT FROM oid
                    AND lower(btrim(regexp_replace(x.full_name,'[[:space:]]+',' ','g')))=lower(first_text))
                    THEN RETURN QUERY SELECT 'duplicate'::text,NULL::uuid; RETURN; END IF;
            END IF;
            IF p_action='create' THEN
                INSERT INTO public.couriers(full_name,is_active) VALUES(first_text,true) RETURNING id INTO oid;
                event_name:='admin.courier_created'; event_data:=jsonb_build_object('full_name',first_text);
            ELSE
                SELECT * INTO c FROM public.couriers WHERE id=oid FOR UPDATE;
                IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
                IF p_action='update' THEN
                    IF c.full_name IS DISTINCT FROM first_text THEN
                        UPDATE public.couriers SET full_name=first_text WHERE id=oid;
                        event_name:='admin.courier_renamed';
                        event_data:=jsonb_build_object('before',jsonb_build_object('full_name',c.full_name),'after',jsonb_build_object('full_name',first_text));
                    END IF;
                ELSE
                    UPDATE public.couriers SET is_active=p_active WHERE id=oid;
                    IF c.is_active IS DISTINCT FROM p_active THEN
                        event_name:=CASE WHEN p_active THEN 'admin.courier_activated' ELSE 'admin.courier_deactivated' END;
                        event_data:=jsonb_build_object('full_name',c.full_name,'is_active',p_active);
                    END IF;
                END IF;
            END IF;
        ELSIF p_kind='section' THEN
            aggregate_name:='archive_section';
            IF p_action<>'active' THEN
                IF length(first_text)>120 THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
                IF EXISTS (SELECT 1 FROM public.archive_sections x WHERE x.id IS DISTINCT FROM oid AND lower(x.name)=lower(first_text))
                    THEN RETURN QUERY SELECT 'duplicate'::text,NULL::uuid; RETURN; END IF;
            END IF;
            IF p_action='create' THEN
                INSERT INTO public.archive_sections(name) VALUES(first_text) RETURNING id INTO oid;
                event_name:='admin.section_created'; event_data:=jsonb_build_object('name',first_text);
            ELSE
                SELECT * INTO sec FROM public.archive_sections WHERE id=oid FOR UPDATE;
                IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
                IF p_action='update' THEN
                    IF sec.name IS DISTINCT FROM first_text THEN
                        UPDATE public.archive_sections SET name=first_text WHERE id=oid;
                        event_name:='admin.section_updated'; event_data:=jsonb_build_object('before',jsonb_build_object('name',sec.name),'after',jsonb_build_object('name',first_text));
                    END IF;
                ELSE
                    IF NOT p_active AND EXISTS (
                        SELECT 1 FROM public.archive_shelves x WHERE x.section_name=sec.name AND
                        (x.is_active OR EXISTS (SELECT 1 FROM public.box_placements bp WHERE bp.shelf_id=x.id AND bp.removed_at IS NULL)
                         OR EXISTS (SELECT 1 FROM public.card_placements cp WHERE cp.shelf_id=x.id AND cp.removed_at IS NULL)))
                        THEN RETURN QUERY SELECT 'section_occupied'::text,NULL::uuid; RETURN; END IF;
                    UPDATE public.archive_sections SET is_active=p_active WHERE id=oid;
                    IF sec.is_active IS DISTINCT FROM p_active THEN
                        event_name:=CASE WHEN p_active THEN 'admin.section_activated' ELSE 'admin.section_deactivated' END;
                        event_data:=jsonb_build_object('name',sec.name,'is_active',p_active);
                    END IF;
                END IF;
            END IF;
        ELSE
            aggregate_name:='archive_shelf';
            IF p_action IN ('create','update') AND NOT EXISTS (SELECT 1 FROM public.archive_sections WHERE name=first_text AND is_active)
                THEN RETURN QUERY SELECT 'section_inactive'::text,NULL::uuid; RETURN; END IF;
            IF p_action='create' THEN
                INSERT INTO public.archive_shelves(section_name,shelf_name,is_active) VALUES(first_text,second_text,true) RETURNING id INTO oid;
                event_name:='admin.shelf_created'; event_data:=jsonb_build_object('section_name',first_text,'shelf_name',second_text);
            ELSE
                SELECT * INTO sh FROM public.archive_shelves WHERE id=oid FOR UPDATE;
                IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
                IF p_action='active' AND p_active AND EXISTS (SELECT 1 FROM public.archive_sections WHERE name=sh.section_name AND NOT is_active)
                    THEN RETURN QUERY SELECT 'section_inactive'::text,NULL::uuid; RETURN; END IF;
                IF p_action='update' THEN
                    before_data:=jsonb_build_object('section_name',sh.section_name,'shelf_name',sh.shelf_name);
                    UPDATE public.archive_shelves SET section_name=first_text,shelf_name=second_text WHERE id=oid;
                    event_name:='admin.shelf_updated';
                    event_data:=jsonb_build_object('before',before_data,'after',jsonb_build_object('section_name',first_text,'shelf_name',second_text));
                ELSE
                    IF NOT p_active AND (EXISTS (SELECT 1 FROM public.box_placements WHERE shelf_id=oid AND removed_at IS NULL)
                        OR EXISTS (SELECT 1 FROM public.card_placements WHERE shelf_id=oid AND removed_at IS NULL))
                        THEN RETURN QUERY SELECT 'occupied'::text,NULL::uuid; RETURN; END IF;
                    UPDATE public.archive_shelves SET is_active=p_active WHERE id=oid;
                    IF sh.is_active IS DISTINCT FROM p_active THEN
                        event_name:=CASE WHEN p_active THEN 'admin.shelf_activated' ELSE 'admin.shelf_deactivated' END;
                        event_data:=jsonb_build_object('section_name',sh.section_name,'shelf_name',sh.shelf_name,'is_active',p_active);
                    END IF;
                END IF;
            END IF;
        END IF;
        IF event_name IS NOT NULL THEN
            INSERT INTO public.admin_security_audit(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
                VALUES(event_name,aggregate_name,oid,a.id,event_data);
        END IF;
        RETURN QUERY SELECT 'ok'::text,oid;
    END $fn$
    """)

    op.execute("""
        CREATE FUNCTION public.medarchive_active_system_unit_user_guard()
        RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp AS $fn$
        DECLARE enabled boolean;
        BEGIN
            IF NEW.is_active AND NEW.role IN ('archive','central_office') THEN
                SELECT is_active INTO enabled FROM public.locations WHERE kind=NEW.role FOR SHARE;
                IF enabled IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'Выберите действующее подразделение' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $fn$
    """)
    op.execute("""
        CREATE TRIGGER trg_active_system_unit_user BEFORE INSERT OR UPDATE OF role,is_active
        ON public.users FOR EACH ROW EXECUTE FUNCTION public.medarchive_active_system_unit_user_guard()
    """)


def downgrade():
    raise RuntimeError("Restore a verified pre-upgrade backup")
