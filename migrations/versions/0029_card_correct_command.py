"""I10 protected card correction command."""
from alembic import op

revision = "0029_card_correct_command"
down_revision = "0028_permission_command"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_correct_card(uuid, uuid, text, date, text)"


def upgrade():
    # Existing trigger functions resolve unqualified application relations.
    # public must be trusted before adding it to the fixed search path.
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    op.execute("""DO $guard$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=\'medarchive_runtime\') THEN
            REVOKE CREATE ON SCHEMA public FROM medarchive_runtime;
            IF pg_catalog.has_schema_privilege(\'medarchive_runtime\',\'public\',\'CREATE\') THEN
                RAISE EXCEPTION \'Unsafe runtime schema CREATE privilege\';
            END IF;
        END IF;
    END $guard$""")
    op.execute("""
        CREATE FUNCTION public.medarchive_correct_card(
            p_actor uuid, p_card uuid, p_name text, p_birth date, p_reason text
        ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $fn$
        DECLARE
            actor public.users%ROWTYPE;
            card public.cards%ROWTYPE;
            normalized_name text;
        BEGIN
            normalized_name := pg_catalog.btrim(pg_catalog.regexp_replace(p_name, '[[:space:]]+', ' ', 'g'));
            IF normalized_name IS NULL OR normalized_name='' OR p_birth IS NULL
                OR p_reason IS NULL OR pg_catalog.btrim(p_reason)='' THEN RETURN 'invalid'; END IF;
            SELECT * INTO actor FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT actor.is_active OR actor.role NOT IN ('branch','central_office','archive','admin')
                THEN RETURN 'forbidden'; END IF;
            PERFORM 1 FROM public.user_permissions WHERE user_id=p_actor AND permission_code='card_correct' FOR UPDATE;
            IF NOT FOUND THEN RETURN 'no_grant'; END IF;
            SELECT * INTO card FROM public.cards WHERE id=p_card FOR UPDATE;
            IF NOT FOUND THEN RETURN 'unavailable'; END IF;
            IF actor.role<>'admin' AND NOT EXISTS (
                SELECT 1 FROM public.locations l
                WHERE l.is_active AND l.kind=actor.role
                  AND (actor.role<>'branch' OR l.branch_id=actor.branch_id)
                  AND (l.id=card.current_location_id OR EXISTS (
                    SELECT 1 FROM public.shipments s WHERE s.id=card.current_shipment_id
                      AND s.status IN ('in_transit','partially_received')
                      AND l.id IN (s.from_location_id,s.to_location_id)
                  ))
            ) THEN RETURN 'unavailable'; END IF;
            IF card.full_name=normalized_name AND card.date_of_birth=p_birth THEN RETURN 'unchanged'; END IF;
            UPDATE public.cards SET full_name=normalized_name,date_of_birth=p_birth WHERE id=p_card;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES('card.corrected','card',p_card,p_actor,pg_catalog.jsonb_build_object(
                'before',pg_catalog.jsonb_build_object('full_name',card.full_name,'date_of_birth',card.date_of_birth),
                'after',pg_catalog.jsonb_build_object('full_name',normalized_name,'date_of_birth',p_birth),
                'reason',pg_catalog.btrim(p_reason),'actor_name',actor.full_name));
            RETURN 'ok';
        END
        $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
        DO $grant$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
                GRANT EXECUTE ON FUNCTION public.medarchive_correct_card(uuid,uuid,text,date,text) TO medarchive_runtime;
            END IF;
        END
        $grant$
    """)


def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
