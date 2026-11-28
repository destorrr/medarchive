"""Coupled P09 and ordinary transport rehearsal on empty synthetic history.

Rollback-only; not a production migration or permission to convert retained data.
"""
from sqlalchemy import text
from medarchive.adapters.postgresql.target_ordinary_cutover import rehearse_ordinary_manifest_constraints


async def rehearse_grouped_request_constraints(connection):
    if not connection.in_transaction():
        raise RuntimeError("Rehearsal requires an enclosing transaction")
    async with connection.begin_nested():
        await connection.execute(text("""
            LOCK TABLE public.archive_requests, public.archive_request_items,
                public.shipments IN ACCESS EXCLUSIVE MODE
        """))
        if await connection.scalar(text("SELECT EXISTS (SELECT 1 FROM public.archive_requests)")):
            raise RuntimeError("Grouped rehearsal requires empty request history")
        await rehearse_ordinary_manifest_constraints(connection, include_p09=True)
        await connection.execute(text("""
            ALTER TABLE public.archive_requests
                DROP CONSTRAINT archive_requests_status_check,
                DROP CONSTRAINT ck_archive_request_fulfillment,
                ALTER COLUMN card_id DROP NOT NULL,
                ALTER COLUMN status SET DEFAULT 'draft',
                ADD CONSTRAINT archive_requests_status_check CHECK (
                    status IN ('draft','submitted','processing','completed','cancelled')
                ),
                ADD CONSTRAINT ck_rehearsal_grouped_parent CHECK (
                    card_id IS NULL AND fulfillment_shipment_id IS NULL
                )
        """))
        await connection.execute(text("DROP TRIGGER trg_archive_request_guard ON public.archive_requests"))
        await connection.execute(text("DROP TRIGGER trg_archive_request_transition_metadata_immutable ON public.archive_requests"))
        await connection.execute(text("""
            CREATE FUNCTION public.medarchive_rehearsal_parent_guard()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $body$
            BEGIN
                IF TG_OP='INSERT' THEN
                    IF NEW.status <> 'draft' OR NOT EXISTS (
                        SELECT 1 FROM public.users WHERE id=NEW.requested_by
                        AND role='central_office' AND is_active
                    ) THEN
                        RAISE EXCEPTION 'Target request requires active central office creator and draft'
                            USING ERRCODE='23514';
                    END IF;
                ELSE
                    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.requested_by IS DISTINCT FROM OLD.requested_by
                       OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NOT (
                        NEW.status=OLD.status OR
                        (OLD.status='draft' AND NEW.status IN ('submitted','cancelled')) OR
                        (OLD.status='submitted' AND NEW.status IN ('processing','cancelled')) OR
                        (OLD.status='processing' AND NEW.status IN ('completed','cancelled'))
                    ) THEN
                        RAISE EXCEPTION 'Invalid grouped parent transition' USING ERRCODE='23514';
                    END IF;
                END IF;
                RETURN NEW;
            END
            $body$
        """))
        await connection.execute(text("""
            CREATE TRIGGER trg_rehearsal_parent_guard
            BEFORE INSERT OR UPDATE ON public.archive_requests
            FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_parent_guard()
        """))
        await connection.execute(text("REVOKE ALL ON FUNCTION public.medarchive_rehearsal_parent_guard() FROM PUBLIC"))
        # Preserve the legacy route/metadata guards except the status transition
        # predicate, which must accept the target P09 partial receipt state.
        definition = await connection.scalar(text("""
            SELECT pg_get_functiondef('public.medarchive_guard_shipment_update()'::regprocedure)
        """))
        old = "OLD.status = 'in_transit' AND NEW.status NOT IN ('in_transit', 'received', 'exception')"
        if old not in definition:
            raise RuntimeError("Unexpected shipment transition guard definition")
        definition = definition.replace(old,
            "OLD.status = 'in_transit' AND NEW.status NOT IN ('in_transit', 'received', 'exception', 'partially_received')")
        old = "(OLD.status = 'received' AND NEW.status <> 'received')"
        if old not in definition:
            raise RuntimeError("Unexpected terminal shipment guard definition")
        definition = definition.replace(old,
            "(OLD.status = 'partially_received' AND NEW.status NOT IN ('partially_received','received')) OR " + old)
        await connection.execute(text(definition))
