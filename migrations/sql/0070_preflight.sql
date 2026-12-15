-- Shared by the read-only report (0069+) and the locked final gate.
WITH limits AS (
    SELECT extract(year FROM transaction_timestamp() AT TIME ZONE $1)::int AS upper_year
), origins AS (
    SELECT aggregate_id, actor_user_id, payload, count(*) OVER (PARTITION BY aggregate_id) AS events
    FROM public.domain_events WHERE event_type='box.created' AND aggregate_type='box'
), issues AS (
    SELECT 'box_year' AS issue, packing_mode AS mode, service_year
    FROM public.boxes CROSS JOIN limits
    WHERE CASE packing_mode
        WHEN 'initial' THEN service_year IS NULL OR service_year NOT BETWEEN 1900 AND upper_year
        WHEN 'mixed' THEN service_year IS NOT NULL
        ELSE true END
    UNION ALL
    SELECT 'card_year', NULL, service_year FROM public.cards CROSS JOIN limits
    WHERE service_year IS NULL OR service_year NOT BETWEEN 1900 AND upper_year
    UNION ALL
    SELECT 'active_initial', b.packing_mode, b.service_year
    FROM public.box_card_memberships m JOIN public.boxes b ON b.id=m.box_id
    JOIN public.cards c ON c.id=m.card_id
    WHERE m.removed_at IS NULL AND b.packing_mode='initial'
      AND (c.service_year IS DISTINCT FROM b.service_year OR c.origin_branch_id IS DISTINCT FROM b.origin_branch_id)
    UNION ALL
    SELECT 'box_origin', b.packing_mode, b.service_year
    FROM public.boxes b LEFT JOIN public.locations l ON l.id=b.origin_location_id
    LEFT JOIN origins e ON e.aggregate_id=b.id
    WHERE l.id IS NULL OR l.branch_id IS DISTINCT FROM b.origin_branch_id
       OR (b.packing_mode='initial' AND (l.kind<>'branch' OR b.origin_branch_id IS NULL))
       OR e.events IS DISTINCT FROM 1 OR e.actor_user_id IS DISTINCT FROM b.created_by
       OR (e.payload->>'location_id') IS DISTINCT FROM l.id::text
       OR (e.payload->>'box_number') IS DISTINCT FROM b.box_number
       OR (e.payload ? 'mode' AND e.payload->>'mode' IS DISTINCT FROM b.packing_mode)
       OR (e.payload ? 'origin_branch_id' AND e.payload->>'origin_branch_id' IS DISTINCT FROM b.origin_branch_id::text)
)
SELECT issue, mode, service_year, count(*) AS total FROM issues GROUP BY 1,2,3 ORDER BY 1,2,3
