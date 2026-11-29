"""Coupled P09 and ordinary transport rehearsal on empty synthetic history.

Rollback-only; not a production migration or permission to convert retained data.
"""
from sqlalchemy import text
from medarchive.adapters.postgresql.reconciliation import inspect_cutover_review, inspect_cutover_review_sync
from medarchive.adapters.postgresql.target_ordinary_cutover import install_ordinary_manifest_constraints_sync


def _lock_cutover_inputs(connection):
    # Lock inventory inputs before the E3 review. No repairs, no
    # implicit disposition, and no DDL if any conflict remains.
    connection.execute(text("""
        LOCK TABLE public.archive_requests, public.archive_request_items,
            public.shipments, public.shipment_cards, public.shipment_boxes,
            public.cards, public.boxes, public.box_cycles, public.box_card_memberships,
            public.card_placements, public.box_placements, public.archive_shelves,
            public.users, public.couriers, public.locations
        IN ACCESS EXCLUSIVE MODE
    """))


def _require_clear_review(review):
    if not review.clear:
        details = ", ".join(f"{name}={count}" for name, count in review.blockers)
        raise RuntimeError("E3 reconciliation blocks target cutover: " + details)


def _install_grouped_constraints(connection):
    if connection.scalar(text("SELECT EXISTS (SELECT 1 FROM public.archive_requests)")):
        raise RuntimeError("Grouped rehearsal requires empty request history")
    install_ordinary_manifest_constraints_sync(connection, include_p09=True)
    connection.execute(text("""
        CREATE TABLE public.grouped_fulfillment_courier_snapshot (
            shipment_id uuid PRIMARY KEY REFERENCES public.shipments(id) ON DELETE RESTRICT,
            courier_name text NOT NULL CHECK (btrim(courier_name) <> '')
        )
    """))
    connection.execute(text("REVOKE ALL ON public.grouped_fulfillment_courier_snapshot FROM PUBLIC"))

    # The retired single-card parent reservation must not coexist with
    # the target item reservation model. Rehearsal has already proved
    # the parent table empty; retain columns for coordinated ORM cutover.
    connection.execute(text("""
        DROP INDEX public.uq_card_one_active_archive_request
    """))
    connection.execute(text("""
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
                AND fulfilled_by IS NULL AND completed_at IS NULL AND result_note IS NULL
            )
    """))
    connection.execute(text("DROP TRIGGER trg_archive_request_guard ON public.archive_requests"))
    connection.execute(text("DROP TRIGGER trg_archive_request_transition_metadata_immutable ON public.archive_requests"))
    connection.execute(text("""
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
    connection.execute(text("""
        CREATE TRIGGER trg_rehearsal_parent_guard
        BEFORE INSERT OR UPDATE ON public.archive_requests
        FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_parent_guard()
    """))
    connection.execute(text("REVOKE ALL ON FUNCTION public.medarchive_rehearsal_parent_guard() FROM PUBLIC"))
    # A target parent cannot complete issued positions without a real
    # fulfillment; a handover must cover every extracted position.
    connection.execute(text("""
        CREATE FUNCTION public.medarchive_rehearsal_parent_fulfillment()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $body$
        DECLARE pid uuid; parent_state text; sid uuid; ship_state text;
        BEGIN
            IF TG_TABLE_NAME='archive_requests' THEN
                pid:=NEW.id;
            ELSIF TG_TABLE_NAME='archive_request_items' THEN
                pid:=NEW.request_id;
            ELSE
                pid:=NEW.request_id;
            END IF;
            IF pid IS NULL THEN RETURN NULL; END IF;
            SELECT status INTO parent_state FROM public.archive_requests
                WHERE id=pid FOR UPDATE;
            SELECT id,status INTO sid,ship_state FROM public.shipments
                WHERE request_id=pid;
            IF EXISTS (
                SELECT 1 FROM public.archive_request_items i
                WHERE i.request_id=pid
                AND i.status IN ('issued_pending_receipt','completed')
                AND NOT EXISTS (
                    SELECT 1 FROM public.shipment_cards sc
                    JOIN public.shipments s ON s.id=sc.shipment_id
                    WHERE s.request_id=pid AND sc.request_item_id=i.id
                      AND sc.card_id=i.card_id AND s.handed_over_at IS NOT NULL
                )
            ) OR (sid IS NOT NULL AND parent_state NOT IN ('processing','completed','cancelled'))
            OR (ship_state IN ('in_transit','partially_received','received') AND EXISTS (
                SELECT 1 FROM public.archive_request_items
                WHERE request_id=pid AND status='extracted'
            )) THEN
                RAISE EXCEPTION 'Grouped request fulfillment is incomplete'
                    USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END
        $body$
    """))
    for table in ("archive_requests","archive_request_items","shipments"):
        connection.execute(text(f"""
            CREATE CONSTRAINT TRIGGER trg_rehearsal_parent_fulfillment
            AFTER INSERT OR UPDATE ON public.{table}
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            EXECUTE FUNCTION public.medarchive_rehearsal_parent_fulfillment()
        """))
    connection.execute(text("REVOKE ALL ON FUNCTION public.medarchive_rehearsal_parent_fulfillment() FROM PUBLIC"))
    # Preserve the legacy route/metadata guards except the status transition
    # predicate, which must accept the target P09 partial receipt state.
    definition = connection.scalar(text("""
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
    connection.execute(text(definition))

    # Final route boundary: reject legacy incident state and excluded
    # routes even for draft rows, before deferred manifest validation.
    connection.execute(text("""
        CREATE FUNCTION public.medarchive_rehearsal_route_guard()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $body$
        DECLARE source_kind text; destination_kind text;
        BEGIN
            SELECT kind INTO source_kind FROM public.locations WHERE id=NEW.from_location_id;
            SELECT kind INTO destination_kind FROM public.locations WHERE id=NEW.to_location_id;
            IF NOT coalesce(
                (source_kind IN ('branch','central_office') AND destination_kind='archive'
                    AND NEW.request_id IS NULL)
                OR (source_kind='archive' AND destination_kind='central_office'
                    AND NEW.request_id IS NOT NULL), false
            ) OR NEW.status='exception' THEN
                RAISE EXCEPTION 'Unsupported target shipment route or state' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END
        $body$
    """))
    connection.execute(text("""
        CREATE TRIGGER trg_rehearsal_route_guard
        BEFORE INSERT OR UPDATE ON public.shipments
        FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_route_guard()
    """))
    connection.execute(text("""
        REVOKE ALL ON FUNCTION public.medarchive_rehearsal_route_guard() FROM PUBLIC
    """))

    # Enforce removal of the retired incident state and its metadata
    # declaratively, in addition to the immediate route guard.
    connection.execute(text("""
        ALTER TABLE public.shipments
            DROP CONSTRAINT shipments_status_check,
            DROP CONSTRAINT ck_shipment_handover_time,
            DROP CONSTRAINT ck_shipment_exception_fields,
            ADD CONSTRAINT shipments_status_check CHECK (
                status IN ('draft','in_transit','partially_received','received','cancelled')
                AND (status <> 'partially_received' OR request_id IS NOT NULL)
            ),
            ADD CONSTRAINT ck_shipment_handover_time CHECK (
                (status IN ('draft','cancelled') AND handed_over_at IS NULL)
                OR (status IN ('in_transit','partially_received','received')
                    AND handed_over_at IS NOT NULL)
            ),
            ADD CONSTRAINT ck_target_no_incident_metadata CHECK (
                exception_at IS NULL AND exception_by IS NULL AND exception_note IS NULL
            )
    """))


def install_grouped_request_constraints_sync(connection):
    """Synchronous coupled DDL, suitable for Alembic's connection.

    This candidate supports empty workflow history only. The caller owns
    rollback/commit; do not activate against the existing legacy writers.
    """
    if not connection.in_transaction():
        raise RuntimeError("Cutover requires an enclosing transaction")
    with connection.begin_nested():
        _lock_cutover_inputs(connection)
        _require_clear_review(inspect_cutover_review_sync(connection))
        _install_grouped_constraints(connection)


async def rehearse_grouped_request_constraints(connection):
    """Use the identical DDL under the existing async rehearsal boundary."""
    if not connection.in_transaction():
        raise RuntimeError("Rehearsal requires an enclosing transaction")
    async with connection.begin_nested():
        await connection.run_sync(_lock_cutover_inputs)
        _require_clear_review(await inspect_cutover_review(connection))
        await connection.run_sync(_install_grouped_constraints)
