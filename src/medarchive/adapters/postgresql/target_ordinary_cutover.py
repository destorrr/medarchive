"""Coupled transport and ordinary manifest rehearsal.

Not a production migration. The caller must roll back the enclosing rehearsal
transaction. P09 parent conversion and effective correction projection remain
prerequisites for production activation.
"""
from sqlalchemy import text

from medarchive.adapters.postgresql.target_transport_cutover import install_transport_constraints_sync


def install_ordinary_manifest_constraints_sync(connection, *, include_p09=False):
    if not connection.in_transaction():
        raise RuntimeError("Rehearsal requires an enclosing transaction")
    with connection.begin_nested():
        connection.execute(text("""
            LOCK TABLE public.shipments, public.shipment_boxes,
                public.shipment_cards, public.shipment_discrepancies, public.cards, public.boxes,
                public.box_card_memberships, public.box_cycles,
                public.archive_requests, public.archive_request_items
            IN ACCESS EXCLUSIVE MODE
        """))
        if connection.scalar(text("SELECT EXISTS (SELECT 1 FROM public.shipments)")):
            raise RuntimeError("Ordinary manifest rehearsal requires empty shipment history")
        install_transport_constraints_sync(connection)
        # Replace both legacy whole-shipment validators together.
        for table in ("shipments", "shipment_boxes", "shipment_cards", "cards", "boxes"):
            suffix = "shipment_consistency" if table in ("cards", "boxes") else "consistency"
            connection.execute(text(f"DROP TRIGGER trg_{table}_{suffix} ON public.{table}"))
            connection.execute(text(f"DROP TRIGGER trg_{table}_received_manifest ON public.{table}"))
        connection.execute(text("""
            CREATE FUNCTION public.medarchive_rehearsal_manifest_mutation()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp AS $body$
            DECLARE sid uuid; state text;
            BEGIN
                sid := CASE WHEN TG_OP = 'DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
                SELECT status INTO state FROM public.shipments WHERE id=sid FOR UPDATE;
                IF TG_OP = 'UPDATE' AND OLD.shipment_id IS DISTINCT FROM NEW.shipment_id THEN
                    RAISE EXCEPTION 'Manifest shipment identity is immutable' USING ERRCODE='23514';
                END IF;
                IF state = 'draft' THEN
                    IF TG_OP <> 'DELETE' AND NEW.received_at IS NOT NULL THEN
                        RAISE EXCEPTION 'Draft cannot contain receipts' USING ERRCODE='23514';
                    END IF;
                ELSIF TG_OP <> 'UPDATE' THEN
                    RAISE EXCEPTION 'Handed-over manifest is immutable' USING ERRCODE='23514';
                ELSIF state NOT IN ('in_transit','exception','received','partially_received')
                    OR OLD.received_at IS NOT NULL
                    OR NEW.received_at IS NULL
                    OR (to_jsonb(NEW) - 'received_at' - 'received_by')
                       IS DISTINCT FROM (to_jsonb(OLD) - 'received_at' - 'received_by') THEN
                    RAISE EXCEPTION 'Only first individual receipt is allowed' USING ERRCODE='23514';
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END
            $body$
        """))
        p09_enabled = "true" if include_p09 else "false"
        connection.execute(text(f"""
            CREATE FUNCTION public.medarchive_rehearsal_validate_ordinary()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp AS $body$
            DECLARE sid uuid; s record;
            BEGIN
                IF TG_TABLE_NAME = 'shipments' THEN
                    sid := NEW.id;
                ELSIF TG_TABLE_NAME IN ('shipment_boxes','shipment_cards') THEN
                    sid := CASE WHEN TG_OP='DELETE' THEN OLD.shipment_id ELSE NEW.shipment_id END;
                ELSE
                    sid := coalesce(NEW.current_shipment_id, OLD.current_shipment_id);
                END IF;
                IF sid IS NULL THEN RETURN NULL; END IF;
                SELECT sh.*, src.kind AS source_kind, dst.kind AS target_kind INTO s
                FROM public.shipments sh
                JOIN public.locations src ON src.id=sh.from_location_id
                JOIN public.locations dst ON dst.id=sh.to_location_id
                WHERE sh.id=sid FOR UPDATE OF sh;
                IF NOT FOUND THEN RETURN NULL; END IF;
                IF s.source_kind = 'archive' AND s.target_kind = 'central_office' AND {p09_enabled} THEN
                    PERFORM public.medarchive_validate_target_receipts(sid);
                    IF EXISTS (
                        SELECT 1 FROM public.shipment_cards sc JOIN public.cards c ON c.id=sc.card_id
                        WHERE sc.shipment_id=sid AND sc.received_at IS NOT NULL
                          AND c.current_shipment_id=sid
                    ) THEN
                        RAISE EXCEPTION 'Received P09 card still in transit' USING ERRCODE='23514';
                    END IF;
                    RETURN NULL;
                END IF;
                IF s.source_kind NOT IN ('branch','central_office') OR s.target_kind <> 'archive' THEN
                    RAISE EXCEPTION 'Rehearsal supports ordinary routes only' USING ERRCODE='23514';
                END IF;
                PERFORM public.medarchive_validate_target_receipts(sid);
                IF s.handed_over_at IS NOT NULL THEN
                    PERFORM public.medarchive_validate_target_manifest(sid);
                    IF EXISTS (
                        SELECT 1 FROM public.shipment_boxes sb
                        JOIN public.boxes b ON b.id=sb.box_id
                        WHERE sb.shipment_id=sid AND (
                            (sb.received_at IS NOT NULL AND b.current_shipment_id=sid)
                            OR (sb.received_at IS NULL AND NOT EXISTS (
                                SELECT 1 FROM public.box_cycles cy
                                JOIN public.box_card_memberships m ON m.box_cycle_id=cy.id
                                WHERE cy.box_id=b.id AND cy.ended_at IS NULL AND m.removed_at IS NULL
                            ))
                        )
                    ) THEN
                        RAISE EXCEPTION 'Invalid outstanding box or receipt pointer' USING ERRCODE='23514';
                    END IF;
                END IF;
                RETURN NULL;
            END
            $body$
        """))
        for table in ("shipment_boxes", "shipment_cards"):
            connection.execute(text(f"DROP TRIGGER trg_{table}_draft_only ON public.{table}"))
            connection.execute(text(f"""
                CREATE TRIGGER trg_{table}_rehearsal_mutation
                BEFORE INSERT OR UPDATE OR DELETE ON public.{table}
                FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_manifest_mutation()
            """))
        for table in ("shipments", "shipment_boxes", "shipment_cards", "cards", "boxes"):
            events = ("INSERT OR UPDATE OR DELETE" if table in ("shipment_boxes", "shipment_cards")
                      else "INSERT OR UPDATE" if table == "shipments" else "UPDATE")
            connection.execute(text(f"""
                CREATE CONSTRAINT TRIGGER trg_{table}_rehearsal_manifest
                AFTER {events} ON public.{table}
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                EXECUTE FUNCTION public.medarchive_rehearsal_validate_ordinary()
            """))
        # Keep the historical manifest receipt untouched. Effective receipt
        # comes from the explicit invalidation evidence and a subsequent
        # independently recorded receipt. This is a rehearsal read boundary,
        # not a protected command or a permission to move a box.
        connection.execute(text("""
            CREATE FUNCTION public.medarchive_rehearsal_effective_box_receipt(
                p_shipment uuid, p_box uuid
            ) RETURNS timestamptz LANGUAGE plpgsql STABLE SECURITY INVOKER
            SET search_path=pg_catalog,pg_temp AS $body$
            DECLARE first_receipt timestamptz; effective_time timestamptz;
                    effective_count bigint;
            BEGIN
                SELECT received_at INTO first_receipt FROM public.shipment_boxes
                WHERE shipment_id=p_shipment AND box_id=p_box;
                IF first_receipt IS NULL THEN RETURN NULL; END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM public.box_receipt_invalidations
                    WHERE shipment_id=p_shipment AND box_id=p_box
                ) THEN RETURN first_receipt; END IF;
                SELECT count(*),max(e.occurred_at) INTO effective_count,effective_time
                FROM public.domain_events e
                WHERE e.aggregate_type='shipment' AND e.aggregate_id=p_shipment
                  AND e.event_type='shipment.box_received'
                  AND e.payload->>'shipment_id'=p_shipment::text
                  AND e.payload->>'box_id'=p_box::text
                  AND e.payload->'version'='1'::jsonb
                  AND e.correction_of_event_id IS NULL AND e.actor_user_id IS NOT NULL
                  AND e.occurred_at >= first_receipt
                  AND NOT EXISTS (
                      SELECT 1 FROM public.box_receipt_invalidations i
                      WHERE i.receipt_event_id=e.id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM public.box_receipt_invalidations i
                      WHERE i.shipment_id=p_shipment AND i.box_id=p_box
                        AND e.occurred_at < i.invalidated_at
                  );
                IF effective_count > 1 THEN
                    RAISE EXCEPTION 'Multiple effective box receipts' USING ERRCODE='23514';
                END IF;
                RETURN effective_time;
            END
            $body$
        """))
        connection.execute(text("""
            REVOKE ALL ON FUNCTION public.medarchive_rehearsal_effective_box_receipt(uuid,uuid) FROM PUBLIC
        """))
        connection.execute(text("""
            CREATE FUNCTION public.medarchive_rehearsal_effective_closure()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $body$
            BEGIN
                IF NEW.status='received' AND EXISTS (
                    SELECT 1 FROM public.shipment_boxes sb
                    WHERE sb.shipment_id=NEW.id AND
                        public.medarchive_rehearsal_effective_box_receipt(sb.shipment_id,sb.box_id) IS NULL
                ) THEN
                    RAISE EXCEPTION 'Shipment requires effective box receipts' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END
            $body$
        """))
        connection.execute(text("""
            CREATE TRIGGER trg_rehearsal_effective_closure
            BEFORE UPDATE ON public.shipments
            FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_effective_closure()
        """))
        connection.execute(text("""
            REVOKE ALL ON FUNCTION public.medarchive_rehearsal_effective_closure() FROM PUBLIC
        """))
        # A later receipt resolves a missing-box fact without rewriting it.
        # Extra-box observations are resolved by immutable domain events.
        connection.execute(text("""
            CREATE FUNCTION public.medarchive_rehearsal_discrepancy()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $body$
            DECLARE s record;
            BEGIN
                IF TG_OP <> 'INSERT' THEN
                    RAISE EXCEPTION 'Original discrepancy is immutable' USING ERRCODE='23514';
                END IF;
                SELECT sh.*,src.kind AS source_kind,dst.kind AS target_kind INTO s
                FROM public.shipments sh
                JOIN public.locations src ON src.id=sh.from_location_id
                JOIN public.locations dst ON dst.id=sh.to_location_id
                WHERE sh.id=NEW.shipment_id FOR UPDATE OF sh;
                IF NOT FOUND OR s.source_kind NOT IN ('branch','central_office')
                   OR s.target_kind <> 'archive' OR s.status NOT IN ('in_transit','exception')
                   OR s.handed_over_at IS NULL THEN
                    RAISE EXCEPTION 'Discrepancy requires an outstanding ordinary shipment'
                        USING ERRCODE='23514';
                END IF;
                IF NEW.kind='missing_box' THEN
                    IF NEW.expected_box_id IS NULL OR NEW.observed_box_id IS NOT NULL
                       OR NOT EXISTS (
                           SELECT 1 FROM public.shipment_boxes
                           WHERE shipment_id=s.id AND box_id=NEW.expected_box_id
                             AND received_at IS NULL
                       ) THEN
                        RAISE EXCEPTION 'Missing box must be an outstanding manifest box'
                            USING ERRCODE='23514';
                    END IF;
                ELSIF NEW.kind='extra_box' THEN
                    IF NEW.expected_box_id IS NOT NULL OR NEW.observed_box_id IS NULL OR EXISTS (
                        SELECT 1 FROM public.shipment_boxes
                        WHERE shipment_id=s.id AND box_id=NEW.observed_box_id
                    ) THEN
                        RAISE EXCEPTION 'Extra box cannot be an expected manifest box'
                            USING ERRCODE='23514';
                    END IF;
                END IF;
                RETURN NEW;
            END
            $body$
        """))
        connection.execute(text("""
            CREATE TRIGGER trg_rehearsal_discrepancy
            BEFORE INSERT OR UPDATE OR DELETE ON public.shipment_discrepancies
            FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_discrepancy()
        """))
        connection.execute(text("""
            CREATE FUNCTION public.medarchive_rehearsal_discrepancy_closure()
            RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path=pg_catalog,pg_temp AS $body$
            BEGIN
                IF NEW.status='received' AND EXISTS (
                    SELECT 1 FROM public.shipment_discrepancies d
                    WHERE d.shipment_id=NEW.id AND (
                        (d.kind = 'missing_box' AND NOT EXISTS (
                            SELECT 1 FROM public.shipment_boxes sb
                            WHERE sb.shipment_id=d.shipment_id
                              AND sb.box_id=d.expected_box_id
                              AND public.medarchive_rehearsal_effective_box_receipt(sb.shipment_id,sb.box_id) >= d.recorded_at
                              AND sb.received_by IS NOT NULL
                        )) OR (d.kind <> 'missing_box' AND NOT EXISTS (
                            SELECT 1 FROM public.domain_events e
                            WHERE e.aggregate_type='shipment' AND e.aggregate_id=NEW.id
                              AND e.event_type='shipment.discrepancy_resolved'
                              AND e.payload->>'discrepancy_id'=d.id::text
                        ))
                    )
                ) THEN
                    RAISE EXCEPTION 'Shipment has unresolved discrepancies' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END
            $body$
        """))
        connection.execute(text("""
            CREATE TRIGGER trg_rehearsal_discrepancy_closure
            BEFORE UPDATE ON public.shipments
            FOR EACH ROW EXECUTE FUNCTION public.medarchive_rehearsal_discrepancy_closure()
        """))
        for name in ("medarchive_rehearsal_discrepancy","medarchive_rehearsal_discrepancy_closure"):
            connection.execute(text(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC"))
        for name in ("medarchive_rehearsal_manifest_mutation", "medarchive_rehearsal_validate_ordinary"):
            connection.execute(text(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC"))


async def rehearse_ordinary_manifest_constraints(connection, *, include_p09=False):
    """Async rehearsal and migration use the same DDL implementation."""
    await connection.run_sync(
        install_ordinary_manifest_constraints_sync, include_p09=include_p09
    )
