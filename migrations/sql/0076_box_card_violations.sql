SELECT m.id AS membership_id, m.card_id, m.box_id
FROM public.box_card_memberships m
JOIN public.boxes b ON b.id = m.box_id
JOIN public.cards c ON c.id = m.card_id
WHERE m.removed_at IS NULL
  AND (
    b.status='written_off' OR
    (b.packing_mode='initial' AND c.service_year<>b.service_year)
    OR (b.current_location_id IS NOT NULL AND (
        c.current_location_id IS DISTINCT FROM b.current_location_id
        OR c.current_shipment_id IS NOT NULL
    ))
    OR (b.current_shipment_id IS NOT NULL AND (
        c.current_shipment_id IS DISTINCT FROM b.current_shipment_id
        OR c.current_location_id IS NOT NULL
    ))
  )
