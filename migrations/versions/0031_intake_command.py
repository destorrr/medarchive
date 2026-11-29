"""I10 protected registration of medical cards."""
from alembic import op

revision = "0031_intake_command"
down_revision = "0030_custody_command"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_register_card(uuid,text,text,date,text,text,boolean)"

def upgrade():
    op.execute("""
        CREATE FUNCTION public.medarchive_register_card(
            p_actor uuid, p_number text, p_name text, p_birth date,
            p_phone text, p_source text, p_confirmed boolean
        ) RETURNS TABLE(result_code text, card_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $fn$
        DECLARE
            actor public.users%ROWTYPE;
            loc public.locations%ROWTYPE;
            existing public.cards%ROWTYPE;
            new_id uuid;
            normalized_name text;
        BEGIN
            IF p_number IS NULL OR btrim(p_number)='' OR p_name IS NULL OR btrim(p_name)=''
                OR p_birth IS NULL OR p_source IS NULL OR p_source NOT IN ('manual','medical_system_qr')
                THEN RETURN QUERY SELECT 'invalid'::text,NULL::uuid; RETURN; END IF;
            SELECT * INTO actor FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT actor.is_active OR actor.role<>'branch'
                THEN RETURN QUERY SELECT 'forbidden'::text,NULL::uuid; RETURN; END IF;
            SELECT * INTO loc FROM public.locations WHERE kind='branch'
                AND branch_id=actor.branch_id AND is_active FOR UPDATE;
            IF NOT FOUND THEN RETURN QUERY SELECT 'location'::text,NULL::uuid; RETURN; END IF;
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_number, 741928364));
            SELECT * INTO existing FROM public.cards WHERE card_number=p_number FOR UPDATE;
            IF FOUND THEN
                IF p_source='manual' THEN RETURN QUERY SELECT 'duplicate'::text,NULL::uuid; RETURN; END IF;
                IF existing.full_name<>p_name OR existing.date_of_birth<>p_birth
                    THEN RETURN QUERY SELECT 'conflict'::text,NULL::uuid; RETURN; END IF;
                IF existing.status<>'active' OR existing.current_location_id IS DISTINCT FROM loc.id
                    OR existing.current_shipment_id IS NOT NULL OR existing.custody_status<>'available'
                    THEN RETURN QUERY SELECT 'unavailable'::text,NULL::uuid; RETURN; END IF;
                RETURN QUERY SELECT 'existing'::text,existing.id; RETURN;
            END IF;
            IF p_source='manual' AND p_confirmed IS DISTINCT FROM true THEN
                normalized_name := btrim(regexp_replace(replace(lower(p_name),'ё','е'),'[[:space:]]+',' ','g'));
                IF EXISTS (SELECT 1 FROM public.cards c
                    WHERE (c.current_location_id=loc.id OR EXISTS (
                        SELECT 1 FROM public.shipments sh WHERE sh.id=c.current_shipment_id
                            AND sh.status='in_transit' AND loc.id IN (sh.from_location_id,sh.to_location_id)))
                    AND btrim(regexp_replace(replace(lower(c.full_name),'ё','е'),'[[:space:]]+',' ','g'))=normalized_name)
                    THEN RETURN QUERY SELECT 'confirm'::text,NULL::uuid; RETURN; END IF;
            END IF;
            INSERT INTO public.cards(card_number,full_name,date_of_birth,phone,origin_branch_id,
                current_location_id,status,custody_status,created_by)
            VALUES(p_number,p_name,p_birth,p_phone,actor.branch_id,loc.id,'active','available',p_actor)
            RETURNING id INTO new_id;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES(CASE WHEN p_source='manual' THEN 'card.registered_manually'
                ELSE 'card.registered_from_medical_system_qr' END,'card',new_id,p_actor,
                jsonb_build_object('source',p_source,'location_id',loc.id));
            RETURN QUERY SELECT 'created'::text,new_id;
        END
        $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
        DO $grant$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
                GRANT EXECUTE ON FUNCTION public.medarchive_register_card(uuid,text,text,date,text,text,boolean)
                    TO medarchive_runtime;
            END IF;
        END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
