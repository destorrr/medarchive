"""I10 protected external custody transitions."""
from alembic import op

revision = "0030_custody_command"
down_revision = "0029_card_correct_command"
branch_labels = None
depends_on = None

SIGNATURE = "public.medarchive_external_custody(uuid, uuid, text, text, text)"

def upgrade():
    op.execute("""
        CREATE FUNCTION public.medarchive_external_custody(
            p_actor uuid, p_card uuid, p_state text, p_organization text, p_comment text
        ) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $fn$
        DECLARE
            actor public.users%ROWTYPE;
            card public.cards%ROWTYPE;
            happened timestamptz := pg_catalog.clock_timestamp();
            comment_value text := NULLIF(pg_catalog.btrim(p_comment),'');
            organization_value text := NULLIF(pg_catalog.btrim(p_organization),'');
            event_payload jsonb;
            event_name text;
        BEGIN
            SELECT * INTO actor FROM public.users WHERE id=p_actor FOR UPDATE;
            IF NOT FOUND OR NOT actor.is_active OR actor.role<>'central_office'
                THEN RETURN 'forbidden'; END IF;
            IF p_state IS NULL OR p_state NOT IN ('available','at_court','at_insurance','at_external_organization')
                THEN RETURN 'invalid_state'; END IF;
            IF p_state<>'available' AND organization_value IS NULL THEN RETURN 'organization'; END IF;
            SELECT * INTO card FROM public.cards WHERE id=p_card FOR UPDATE;
            IF NOT FOUND OR card.status<>'active' THEN RETURN 'unavailable'; END IF;
            IF card.current_location_id IS NULL OR card.current_shipment_id IS NOT NULL THEN RETURN 'balance'; END IF;
            IF EXISTS (SELECT 1 FROM public.archive_request_items WHERE card_id=p_card AND reservation_active)
                THEN RETURN 'reserved'; END IF;
            IF NOT EXISTS (SELECT 1 FROM public.locations WHERE id=card.current_location_id
                AND kind='central_office' AND is_active) THEN RETURN 'location'; END IF;
            IF p_state<>'available' AND EXISTS (SELECT 1 FROM public.card_writeoff_requests
                WHERE card_id=p_card AND status IN ('submitted','processing')) THEN RETURN 'writeoff'; END IF;
            IF p_state<>'available' AND card.custody_status<>'available' THEN RETURN 'already_external'; END IF;
            IF EXISTS (SELECT 1 FROM public.box_card_memberships WHERE card_id=p_card AND removed_at IS NULL)
                THEN RETURN 'packed'; END IF;
            IF EXISTS (SELECT 1 FROM public.shipment_cards sc JOIN public.shipments s ON s.id=sc.shipment_id
                WHERE sc.card_id=p_card AND s.status IN ('draft','in_transit','partially_received')
                AND sc.received_at IS NULL) THEN RETURN 'shipment'; END IF;
            IF p_state='available' THEN
                IF card.custody_status='available' THEN RETURN 'already_available'; END IF;
                event_name := 'card.external_custody_returned';
                event_payload := pg_catalog.jsonb_build_object(
                    'previous_external_custody',pg_catalog.jsonb_build_object(
                        'custody_status',card.custody_status,'organization',card.external_organization,
                        'comment',card.external_comment,'external_since',card.external_since),
                    'return_comment',comment_value,'returned_at',happened,
                    'balance_location_id',card.current_location_id);
                UPDATE public.cards SET custody_status='available',external_organization=NULL,
                    external_comment=comment_value,external_since=NULL,updated_at=happened WHERE id=p_card;
            ELSE
                event_name := 'card.external_custody_started';
                event_payload := pg_catalog.jsonb_build_object('custody_status',p_state,
                    'organization',organization_value,'comment',comment_value,'external_since',happened,
                    'balance_location_id',card.current_location_id);
                UPDATE public.cards SET custody_status=p_state,external_organization=organization_value,
                    external_comment=comment_value,external_since=happened,updated_at=happened WHERE id=p_card;
            END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,payload)
            VALUES(event_name,'card',p_card,p_actor,event_payload);
            RETURN 'ok';
        END
        $fn$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute("""
        DO $grant$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='medarchive_runtime') THEN
                GRANT EXECUTE ON FUNCTION public.medarchive_external_custody(uuid,uuid,text,text,text) TO medarchive_runtime;
            END IF;
        END $grant$
    """)

def downgrade():
    op.execute(f"DROP FUNCTION {SIGNATURE}")
