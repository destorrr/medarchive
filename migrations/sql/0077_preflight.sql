-- Run the installed validators against a frozen database. Do not repair rows.
DO $preflight$
DECLARE
    ship_row record;
    request_row record;
BEGIN
    IF (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE p.oid='public.medarchive_assert_box_card_consistency()'::regprocedure
          AND p.proowner=current_user::regrole AND c.relnamespace='public'::regnamespace
          AND encode(sha256(convert_to(pg_get_functiondef(p.oid),'UTF8')),'hex') =
              'aa4e4c5f4a3116ec057f7c060b227fb7e0cc7f6dc35a6096039a1befb9f42892'
          AND c.relname IN ('box_card_memberships','box_cycles','boxes','cards')
          AND t.tgname='trg_' || c.relname || '_box_card_consistency'
          AND t.tgtype=29 AND t.tgenabled='O' AND t.tgqual IS NULL AND t.tgattr=''::int2vector
          AND t.tgconstraint<>0 AND t.tgdeferrable AND t.tginitdeferred) <> 4 THEN
        RAISE EXCEPTION '0077 requires the installed 0076 constraints';
    END IF;
    FOR ship_row IN SELECT id, status, boxed, request_id FROM public.shipments ORDER BY id LOOP
        BEGIN
            PERFORM public.medarchive_validate_target_manifest(ship_row.id);
        EXCEPTION WHEN check_violation THEN
            RAISE EXCEPTION USING ERRCODE=SQLSTATE,
                MESSAGE=SQLERRM,
                DETAIL=format('0077 preflight: shipment=%s status=%s boxed=%s linked_request=%s',
                    ship_row.id, ship_row.status, ship_row.boxed, ship_row.request_id IS NOT NULL);
        END;
    END LOOP;
    FOR request_row IN SELECT id FROM public.archive_requests ar
             WHERE ar.status IN ('draft','submitted','processing') OR EXISTS (
                 SELECT FROM public.archive_request_items i WHERE i.request_id=ar.id)
             ORDER BY id LOOP
        PERFORM public.medarchive_validate_request_reservation(request_row.id);
    END LOOP;
    IF EXISTS (
        SELECT FROM public.shipments s JOIN public.archive_requests r ON r.id=s.request_id
        WHERE s.status<>'cancelled' AND (
            r.status NOT IN ('processing','completed','cancelled')
            OR (s.status='received' AND r.status<>'completed')
            OR (s.status IN ('draft','in_transit','partially_received') AND r.status<>'processing')
            OR (s.status IN ('in_transit','partially_received','received') AND EXISTS (
                SELECT FROM public.archive_request_items i WHERE i.request_id=r.id AND i.status='extracted'))
        )
    ) OR EXISTS (
        SELECT FROM public.archive_request_items i
        WHERE i.status IN ('issued_pending_receipt','completed') AND NOT EXISTS (
            SELECT FROM public.shipment_cards sc JOIN public.shipments s ON s.id=sc.shipment_id
            WHERE s.request_id=i.request_id AND sc.request_item_id=i.id
              AND sc.card_id=i.card_id AND s.handed_over_at IS NOT NULL)
    ) THEN RAISE EXCEPTION '0077 inconsistent request fulfillment' USING ERRCODE='23514';
    END IF;
END $preflight$;
