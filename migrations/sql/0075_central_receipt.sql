        -- The shipment, box and manifest cards are locked and cargo was validated.
        -- Never derive historical contents from current memberships after this point.
        IF sh.request_id IS NULL AND EXISTS (
            SELECT FROM public.locations src, public.locations dst
            WHERE src.id=sh.from_location_id AND src.kind='branch'
              AND dst.id=sh.to_location_id AND dst.kind='central_office'
        ) THEN
            SELECT id INTO STRICT receipt_id FROM public.domain_events ev
            WHERE aggregate_type='shipment' AND aggregate_id=p_ship AND event_type='shipment.box_received'
              AND ev.payload->>'command_id'=p_command::text AND ev.payload->>'box_id'=p_box::text;
            payload:=payload || jsonb_build_object('receipt_event_id',receipt_id,'auto_unpacked',true);
            WITH closed AS (
                UPDATE public.box_card_memberships bm SET removed_at=ts,removed_by=p_actor
                FROM public.shipment_cards sc
                WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND bm.box_id=p_box
                  AND bm.card_id=sc.card_id AND bm.removed_at IS NULL
                RETURNING bm.id,bm.card_id
            )
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            SELECT 'card.removed_from_box','card',card_id,p_actor,ts,
                   payload || jsonb_build_object('membership_id',id,'location_id',sh.to_location_id)
            FROM closed;
            GET DIAGNOSTICS extracted = ROW_COUNT;
            IF extracted<>expected OR EXISTS (
                SELECT FROM public.box_card_memberships WHERE box_id=p_box AND removed_at IS NULL
            ) THEN RAISE EXCEPTION 'Incomplete extraction' USING ERRCODE='23514'; END IF;
            UPDATE public.boxes SET status='written_off',updated_at=ts
            WHERE id=p_box AND status='active' AND current_location_id=sh.to_location_id;
            IF NOT FOUND THEN RAISE EXCEPTION 'Cannot retire delivery box' USING ERRCODE='23514'; END IF;
            INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
            VALUES('box.auto_written_off','box',p_box,p_actor,ts,payload);
        END IF;
-- next
            IF src.kind='branch' AND dst.kind='central_office' AND sh.request_id IS NULL THEN
                SELECT id INTO retirement FROM public.domain_events
                WHERE aggregate_type='box' AND aggregate_id=p_box AND event_type='box.auto_written_off'
                  AND payload->>'receipt_event_id'=p_event::text AND payload->>'shipment_id'=p_ship::text;
            END IF;
            IF retirement IS NOT NULL THEN
                -- Compare event IDs under the same row locks as custody, packing and
                -- correction. A return to the same visible state is still a later operation.
                IF b.status<>'written_off' OR b.current_location_id IS DISTINCT FROM dst.id
                  OR EXISTS (SELECT FROM public.box_receipt_invalidations
                             WHERE shipment_id=p_ship AND box_id=p_box)
                  OR EXISTS (SELECT FROM public.box_card_memberships WHERE box_id=p_box AND removed_at IS NULL)
                  OR EXISTS (SELECT FROM public.box_placements WHERE box_id=p_box AND removed_at IS NULL)
                  OR EXISTS (SELECT FROM public.domain_events ev WHERE ev.aggregate_type='box'
                             AND ev.aggregate_id=p_box AND ev.id>retirement)
                  OR EXISTS (
                    SELECT FROM public.shipment_cards sc JOIN public.cards k ON k.id=sc.card_id
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box AND (
                      k.current_location_id IS DISTINCT FROM dst.id OR k.status<>'active'
                      OR k.custody_status<>'available'
                      OR NOT EXISTS (SELECT FROM public.box_card_memberships bm
                          WHERE bm.box_id=p_box AND bm.card_id=k.id AND bm.removed_at=e.occurred_at
                            AND bm.removed_by=e.actor_user_id)
                      OR EXISTS (SELECT FROM public.box_card_memberships bm
                          WHERE bm.card_id=k.id AND bm.removed_at IS NULL)
                      OR EXISTS (SELECT FROM public.archive_request_items i
                          WHERE i.card_id=k.id AND i.reservation_active)
                      OR EXISTS (SELECT FROM public.card_writeoff_requests w
                          WHERE w.card_id=k.id AND w.status IN ('submitted','processing'))
                      OR EXISTS (SELECT FROM public.domain_events ev WHERE ev.id>retirement AND (
                          (ev.aggregate_type='card' AND ev.aggregate_id=k.id)
                          OR ev.payload->>'card_id'=k.id::text
                          OR (ev.aggregate_type='card_writeoff_request' AND EXISTS (
                              SELECT FROM public.card_writeoff_requests w WHERE w.id=ev.aggregate_id AND w.card_id=k.id))))
                    )
                  ) THEN RETURN 'box'; END IF;
-- next
            IF retirement IS NOT NULL THEN
                restored_at:=clock_timestamp();
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,
                                                 occurred_at,correction_of_event_id,payload)
                VALUES('box.auto_writeoff_reversed','box',p_box,a.id,restored_at,retirement,
                       jsonb_build_object('shipment_id',p_ship,'receipt_event_id',p_event,
                                          'correction_event_id',correction_id,'reason_code',p_reason));
                -- Append new membership intervals while still at the destination.
                -- The original closed intervals and the first transport receipt stay immutable.
                WITH restored AS (
                    INSERT INTO public.box_card_memberships(box_id,card_id,added_by,added_at)
                    SELECT p_box,sc.card_id,a.id,restored_at FROM public.shipment_cards sc
                    WHERE sc.shipment_id=p_ship AND sc.box_id=p_box ORDER BY sc.card_id
                    RETURNING id,card_id
                )
                INSERT INTO public.domain_events(event_type,aggregate_type,aggregate_id,actor_user_id,occurred_at,payload)
                SELECT 'card.added_to_box','card',card_id,a.id,restored_at,
                       jsonb_build_object('box_id',p_box,'shipment_id',p_ship,'membership_id',id,
                                          'correction_event_id',correction_id,'reason_code',p_reason)
                FROM restored;
            END IF;
-- next
            OR (OLD.status='written_off' AND NOT (
                NEW.status='active' AND NEW.current_location_id IS NULL AND NEW.current_shipment_id IS NOT NULL
                AND NEW.service_year IS NOT DISTINCT FROM OLD.service_year
                AND EXISTS (
                    SELECT FROM public.box_receipt_invalidations i
                    JOIN public.shipments s ON s.id=i.shipment_id
                    JOIN public.locations src ON src.id=s.from_location_id AND src.kind='branch'
                    JOIN public.locations dst ON dst.id=s.to_location_id AND dst.kind='central_office'
                    JOIN public.domain_events r ON r.aggregate_type='box' AND r.aggregate_id=i.box_id
                        AND r.event_type='box.auto_written_off' AND r.payload->>'receipt_event_id'=i.receipt_event_id::text
                    JOIN public.domain_events u ON u.correction_of_event_id=r.id AND u.aggregate_type='box'
                        AND u.aggregate_id=i.box_id AND u.event_type='box.auto_writeoff_reversed'
                        AND u.payload->>'correction_event_id'=i.correction_event_id::text
                    WHERE i.box_id=OLD.id AND i.shipment_id=NEW.current_shipment_id
                      AND s.status='in_transit' AND s.to_location_id=OLD.current_location_id
                      AND public.medarchive_rehearsal_effective_box_receipt(s.id,i.box_id) IS NULL
                )
            ))
