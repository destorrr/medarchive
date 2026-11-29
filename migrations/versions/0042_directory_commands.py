"""I10 protected administrative directory mutations."""
from alembic import op

revision = "0042_directory_commands"
down_revision = "0041_writeoff_commands"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_directory(uuid,text,text,uuid,text,text,boolean)"

def upgrade():
    op.execute("""
    CREATE FUNCTION public.medarchive_directory(
        p_actor uuid,p_kind text,p_action text,p_id uuid,p_first text,p_second text,p_active boolean
    ) RETURNS TABLE(result_code text,object_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $fn$
    DECLARE
        a public.users%ROWTYPE;
        b public.branches%ROWTYPE;
        l public.locations%ROWTYPE;
        c public.couriers%ROWTYPE;
        sh public.archive_shelves%ROWTYPE;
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
        IF p_kind IS NULL OR p_kind NOT IN ('branch','courier','shelf')
            OR p_action IS NULL OR p_action NOT IN ('create','update','active')
            OR (p_action='active' AND p_active IS NULL)
            THEN RETURN QUERY SELECT 'action'::text,NULL::uuid; RETURN; END IF;
        IF p_action<>'active' AND (first_text='' OR (p_kind<>'courier' AND second_text=''))
            THEN RETURN QUERY SELECT 'fields'::text,NULL::uuid; RETURN; END IF;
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
        ELSE
            aggregate_name:='archive_shelf';
            IF p_action='create' THEN
                INSERT INTO public.archive_shelves(section_name,shelf_name,is_active) VALUES(first_text,second_text,true) RETURNING id INTO oid;
                event_name:='admin.shelf_created'; event_data:=jsonb_build_object('section_name',first_text,'shelf_name',second_text);
            ELSE
                SELECT * INTO sh FROM public.archive_shelves WHERE id=oid FOR UPDATE;
                IF NOT FOUND THEN RETURN QUERY SELECT 'missing'::text,NULL::uuid; RETURN; END IF;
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
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
    DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
            GRANT EXECUTE ON FUNCTION public.medarchive_directory(uuid,text,text,uuid,text,text,boolean) TO medarchive_runtime;
        END IF;
    END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
