-- Read-only at 0067. $1 and $2 are independent, UUID-keyed synthetic
-- evidence lists. Missing evidence is a blocker, never a default.
WITH years AS (
    SELECT * FROM jsonb_to_recordset($1::jsonb) AS y(card_id uuid, service_year integer)
), provenance AS (
    SELECT * FROM jsonb_to_recordset($2::jsonb)
        AS p(box_id uuid, location_id uuid, branch_id uuid, kind text, mode text, service_year integer)
), origins AS (
    SELECT e.aggregate_id AS box_id, l.id AS location_id, l.kind, l.branch_id, e.actor_user_id,
           e.payload->>'box_number' AS number, e.payload->'initial_card_ids' AS initial_ids
    FROM domain_events e LEFT JOIN locations l ON l.id::text=e.payload->>'location_id'
    WHERE e.aggregate_type='box' AND e.event_type='box.created'
), initial AS (
    SELECT o.box_id, x.card FROM origins o CROSS JOIN LATERAL jsonb_array_elements_text(
        CASE WHEN jsonb_typeof(o.initial_ids)='array' THEN o.initial_ids END) AS x(card)
), members AS (
    SELECT m.*, cy.box_id, cy.started_at, cy.ended_at
    FROM box_card_memberships m LEFT JOIN box_cycles cy ON cy.id=m.box_cycle_id
), active AS (
    SELECT * FROM members WHERE removed_at IS NULL
), ordinary AS (
    SELECT s.id, s.status, s.handed_over_at FROM shipments s
    WHERE s.request_id IS NULL AND s.handed_over_at IS NOT NULL
), cargo AS (
    SELECT e.payload->>'shipment_id' AS shipment, e.payload->>'box_id' AS box,
           e.aggregate_id AS card_id
    FROM domain_events e
    WHERE e.aggregate_type='card' AND e.event_type='card.shipment_handed_over'
), receipts AS (
    SELECT sb.*, medarchive_rehearsal_effective_box_receipt(sb.shipment_id,sb.box_id) AS effective
    FROM shipment_boxes sb
), issues AS (
    SELECT 'card_year' AS issue FROM cards c
    WHERE (SELECT count(*) FROM years y WHERE y.card_id=c.id)<>1
       OR NOT EXISTS (SELECT FROM years y WHERE y.card_id=c.id AND service_year IS NOT NULL)
    UNION ALL
    SELECT 'unmatched_year' FROM years y WHERE NOT EXISTS (SELECT FROM cards WHERE id=y.card_id)
    UNION ALL
    SELECT 'card_identity' FROM cards c LEFT JOIN branches b ON c.origin_branch_id=b.id
    WHERE b.id IS NULL OR nullif(btrim(c.full_name),'') IS NULL
       OR nullif(btrim(c.card_number),'') IS NULL OR c.date_of_birth IS NULL
    UNION ALL
    SELECT 'key_collision' FROM cards c JOIN years y ON y.card_id=c.id
    GROUP BY c.card_number,c.full_name,c.date_of_birth,y.service_year,c.origin_branch_id
    HAVING count(DISTINCT c.id)>1
    UNION ALL
    SELECT 'box_origin' FROM boxes b
    WHERE (SELECT count(*) FROM origins o WHERE o.box_id=b.id)<>1
       OR (SELECT count(*) FROM provenance p WHERE p.box_id=b.id)<>1
       OR NOT EXISTS (
          SELECT FROM origins o JOIN provenance p USING(box_id,location_id)
          WHERE o.box_id=b.id AND o.actor_user_id=b.created_by AND o.number=b.box_number
              AND o.kind=p.kind AND o.branch_id IS NOT DISTINCT FROM p.branch_id AND (
              (p.mode='initial' AND o.kind='branch' AND o.branch_id IS NOT NULL
               AND p.service_year IS NOT NULL)
              OR (p.mode='mixed' AND p.service_year IS NULL)))
    UNION ALL
    SELECT 'unmatched_box' FROM provenance p WHERE NOT EXISTS (SELECT FROM boxes WHERE id=p.box_id)
    UNION ALL
    SELECT 'initial_composition' FROM origins o
    WHERE jsonb_typeof(o.initial_ids) IS DISTINCT FROM 'array'
       OR EXISTS (SELECT FROM initial i WHERE i.box_id=o.box_id GROUP BY card HAVING count(*)>1)
       OR EXISTS (SELECT FROM initial i WHERE i.box_id=o.box_id AND NOT EXISTS (
            SELECT FROM members m WHERE m.box_id=i.box_id AND m.card_id::text=i.card
              AND m.started_at=m.added_at AND m.box_cycle_id IN
                  (SELECT id FROM box_cycles WHERE box_id=i.box_id AND cycle_number=1)))
    UNION ALL
    SELECT 'initial_box_year' FROM provenance p JOIN initial i USING(box_id)
    JOIN years y ON y.card_id::text=i.card
    WHERE p.mode='initial' AND y.service_year IS DISTINCT FROM p.service_year
    UNION ALL
    SELECT 'box_number' FROM boxes b WHERE box_number ~ '^BX-[0-9]+$'
      AND substring(box_number FROM 4)::numeric >=
          (SELECT last_value::numeric + is_called::integer FROM medarchive_box_number_seq)
    UNION ALL
    SELECT 'open_cycles' FROM box_cycles WHERE ended_at IS NULL GROUP BY box_id HAVING count(*)>1
    UNION ALL
    SELECT 'duplicate_membership' FROM active GROUP BY card_id HAVING count(*)>1
    UNION ALL
    SELECT 'missing_cycle' FROM boxes b WHERE NOT EXISTS (SELECT FROM box_cycles WHERE box_id=b.id)
    UNION ALL
    SELECT 'cycle' FROM box_cycles cy LEFT JOIN boxes b ON b.id=cy.box_id
    WHERE b.id IS NULL OR cy.started_by IS NULL OR (cy.ended_at IS NULL)<>(cy.ended_by IS NULL)
       OR cy.ended_at<cy.started_at OR (b.status='written_off' AND cy.ended_at IS NULL)
       OR EXISTS (SELECT FROM box_cycles other WHERE other.box_id=cy.box_id AND other.id<>cy.id
           AND tstzrange(cy.started_at,cy.ended_at) && tstzrange(other.started_at,other.ended_at))
    UNION ALL
    SELECT 'membership' FROM members m LEFT JOIN cards c ON c.id=m.card_id
    LEFT JOIN boxes b ON b.id=m.box_id
    WHERE c.id IS NULL OR b.id IS NULL OR m.added_by IS NULL
       OR (m.removed_at IS NULL)<>(m.removed_by IS NULL)
       OR m.added_at<m.started_at OR m.removed_at<m.added_at OR m.removed_at>m.ended_at
       OR (m.removed_at IS NULL AND (m.ended_at IS NOT NULL OR b.status='written_off' OR c.status='written_off'
           OR (b.current_location_id,b.current_shipment_id) IS DISTINCT FROM
              (c.current_location_id,c.current_shipment_id)))
       OR EXISTS (SELECT FROM members other WHERE other.card_id=m.card_id AND other.id<>m.id
           AND tstzrange(m.added_at,m.removed_at) && tstzrange(other.added_at,other.removed_at))
    UNION ALL
    SELECT 'placement' FROM box_placements p LEFT JOIN boxes b ON b.id=p.box_id
    LEFT JOIN locations l ON l.id=b.current_location_id LEFT JOIN archive_shelves sh ON sh.id=p.shelf_id
    WHERE p.removed_at IS NULL AND (l.kind IS DISTINCT FROM 'archive' OR b.status<>'active'
          OR NOT l.is_active OR sh.is_active IS DISTINCT FROM true OR b.current_shipment_id IS NOT NULL)
    UNION ALL
    SELECT 'individual_placement' FROM card_placements WHERE removed_at IS NULL
    UNION ALL
    SELECT 'open_shipment' FROM shipments WHERE status NOT IN ('cancelled','received')
    UNION ALL
    SELECT 'unboxed_p09' FROM shipments s WHERE request_id IS NOT NULL
      AND status NOT IN ('cancelled','received') AND NOT EXISTS
        (SELECT FROM shipment_boxes WHERE shipment_id=s.id)
    UNION ALL
    SELECT 'transit_pointer' FROM (
        SELECT current_shipment_id FROM cards UNION ALL SELECT current_shipment_id FROM boxes
    ) obj WHERE current_shipment_id IS NOT NULL
    UNION ALL
    SELECT 'empty_manifest' FROM ordinary s WHERE NOT EXISTS
        (SELECT FROM shipment_boxes sb WHERE sb.shipment_id=s.id)
    UNION ALL
    SELECT 'box_manifest' FROM ordinary s JOIN shipment_boxes sb ON sb.shipment_id=s.id
    WHERE NOT EXISTS (SELECT FROM cargo WHERE shipment=s.id::text AND box=sb.box_id::text)
       OR NOT EXISTS (SELECT FROM members m WHERE m.box_id=sb.box_id AND m.added_at<=s.handed_over_at
           AND (m.removed_at IS NULL OR m.removed_at>=s.handed_over_at))
       OR EXISTS (SELECT FROM members m WHERE m.box_id=sb.box_id AND m.added_at<=s.handed_over_at
           AND (m.removed_at IS NULL OR m.removed_at>=s.handed_over_at)
           AND NOT EXISTS (SELECT FROM cargo g WHERE g.shipment=s.id::text
               AND g.box=sb.box_id::text AND g.card_id=m.card_id))
    UNION ALL
    SELECT 'cargo_link' FROM cargo g LEFT JOIN ordinary s ON s.id::text=g.shipment
    WHERE NOT EXISTS (SELECT FROM shipment_boxes sb JOIN members m ON m.box_id=sb.box_id
         WHERE sb.shipment_id=s.id AND sb.box_id::text=g.box AND m.card_id=g.card_id
           AND m.added_at<=s.handed_over_at AND (m.removed_at IS NULL OR m.removed_at>=s.handed_over_at))
    UNION ALL
    SELECT 'duplicate_cargo' FROM cargo GROUP BY shipment,card_id HAVING count(*)>1
    UNION ALL
    SELECT 'receipt' FROM receipts r JOIN shipments s ON s.id=r.shipment_id
    WHERE (r.received_at IS NULL)<>(r.received_by IS NULL) OR r.received_at<s.handed_over_at
       OR (r.received_at IS NOT NULL AND r.effective IS NULL)
       OR (s.status='received' AND r.effective IS NULL)
    UNION ALL
    SELECT 'receipt_events' FROM receipts r
    WHERE (SELECT count(*) FROM domain_events e WHERE e.aggregate_type='shipment'
       AND e.aggregate_id=r.shipment_id AND e.event_type='shipment.box_received'
       AND e.payload->>'box_id'=r.box_id::text AND e.payload->>'shipment_id'=r.shipment_id::text
       AND e.actor_user_id IS NOT NULL
       AND NOT EXISTS (SELECT FROM box_receipt_invalidations i WHERE i.receipt_event_id=e.id))
       <> (r.effective IS NOT NULL)::integer
    UNION ALL
    SELECT 'correction' FROM box_receipt_invalidations i
    LEFT JOIN domain_events a ON a.id=i.receipt_event_id
    LEFT JOIN domain_events b ON b.id=i.correction_event_id
    WHERE a.event_type IS DISTINCT FROM 'shipment.box_received'
       OR b.event_type IS DISTINCT FROM 'shipment.box_receipt_corrected'
       OR b.correction_of_event_id IS DISTINCT FROM a.id OR b.actor_user_id IS DISTINCT FROM i.invalidated_by
       OR a.aggregate_id<>i.shipment_id OR b.aggregate_id<>i.shipment_id
       OR a.payload->>'box_id' IS DISTINCT FROM i.box_id::text
       OR b.payload->>'box_id' IS DISTINCT FROM i.box_id::text
    UNION ALL
    SELECT 'open_discrepancy' FROM shipment_discrepancies d
    WHERE NOT EXISTS (SELECT FROM domain_events e WHERE e.aggregate_id=d.shipment_id
        AND e.event_type='shipment.discrepancy_resolved' AND e.payload->>'discrepancy_id'=d.id::text)
    UNION ALL
    SELECT 'open_request' FROM archive_requests WHERE status IN ('draft','submitted','processing')
    UNION ALL
    SELECT 'request_actor' FROM archive_requests r LEFT JOIN users u ON u.id=r.requested_by
    WHERE r.status IN ('draft','submitted','processing') AND (
        u.role IS DISTINCT FROM 'central_office' OR NOT EXISTS (
            SELECT FROM domain_events e WHERE e.aggregate_id=r.id AND e.event_type='archive_request.created'
                AND e.actor_user_id=r.requested_by) OR
        (r.status='processing' AND NOT EXISTS (SELECT FROM domain_events e
         WHERE e.aggregate_id=r.id AND e.event_type='archive_request.processing_started'
           AND e.actor_user_id IN (SELECT id FROM users WHERE role='archive'))))
    UNION ALL
    SELECT 'active_reservation' FROM archive_request_items WHERE reservation_active
    UNION ALL
    SELECT 'duplicate_reservation' FROM archive_request_items WHERE reservation_active
    GROUP BY card_id HAVING count(*)>1
    UNION ALL
    SELECT 'reservation_conflict' FROM archive_request_items i JOIN cards c ON c.id=i.card_id
    WHERE i.reservation_active AND (c.custody_status<>'available'
        OR EXISTS (SELECT FROM card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
        OR EXISTS (SELECT FROM shipment_cards sc JOIN shipments s ON sc.shipment_id=s.id
             WHERE sc.card_id=i.card_id AND s.status IN ('draft','in_transit','partially_received')
             AND sc.request_item_id IS DISTINCT FROM i.id)
        OR EXISTS (SELECT FROM active a JOIN shipment_boxes sb ON sb.box_id=a.box_id
             JOIN shipments s ON sb.shipment_id=s.id WHERE a.card_id=i.card_id
             AND s.status IN ('draft','in_transit','partially_received') AND sb.received_at IS NULL)
        OR EXISTS (SELECT FROM shipments s WHERE s.id=c.current_shipment_id AND s.request_id IS DISTINCT FROM i.request_id))
    UNION ALL
    SELECT 'shipment_item' FROM shipment_cards sc LEFT JOIN shipments s ON s.id=sc.shipment_id
    LEFT JOIN archive_request_items i ON i.id=sc.request_item_id
    WHERE i.id IS NULL OR i.card_id IS DISTINCT FROM sc.card_id OR i.request_id IS DISTINCT FROM s.request_id
       OR (sc.received_at IS NULL)<>(sc.received_by IS NULL)
       OR (s.status='received' AND sc.received_at IS NULL)
    UNION ALL
    SELECT 'request_link' FROM archive_request_items i
    LEFT JOIN members src ON src.id=i.source_membership_id
    LEFT JOIN members dest ON dest.id=i.returned_membership_id
    LEFT JOIN shipment_cards sc ON sc.request_item_id=i.id
    LEFT JOIN shipments s ON s.id=sc.shipment_id
    WHERE (i.source_membership_id IS NOT NULL AND src.card_id IS DISTINCT FROM i.card_id)
       OR (i.returned_membership_id IS NOT NULL AND dest.card_id IS DISTINCT FROM i.card_id)
       OR (i.status IN ('issued_pending_receipt','completed') AND
           (s.handed_over_at IS NULL OR s.request_id IS DISTINCT FROM i.request_id
            OR sc.card_id IS DISTINCT FROM i.card_id OR (i.status='completed')<>(sc.received_at IS NOT NULL)))
       OR (i.status='extracted' AND EXISTS (SELECT FROM shipments sh WHERE sh.request_id=i.request_id
           AND NOT EXISTS (SELECT FROM shipment_cards x WHERE x.shipment_id=sh.id
               AND x.card_id=i.card_id AND x.request_item_id=i.id)))
    UNION ALL
    SELECT 'cancelled_residue' FROM archive_requests r WHERE r.status='cancelled' AND
        (EXISTS (SELECT FROM shipments s WHERE s.request_id=r.id AND s.status<>'cancelled')
         OR EXISTS (SELECT FROM archive_request_items i WHERE i.request_id=r.id AND
             (i.reservation_active OR (i.status='cancelled' AND i.extracted_at IS NOT NULL
                 AND i.returned_membership_id IS NULL))))
    UNION ALL
    SELECT 'empty_completion' FROM archive_requests r WHERE r.status='completed'
      AND NOT EXISTS (SELECT FROM shipments s WHERE s.request_id=r.id)
      AND (NOT EXISTS (SELECT FROM archive_request_items WHERE request_id=r.id AND status IN ('not_found','removed_by_archive'))
           OR EXISTS (SELECT FROM archive_request_items WHERE request_id=r.id
                      AND status NOT IN ('not_found','removed_by_archive','removed_by_central_office')))
)
SELECT issue, count(*) AS total FROM issues GROUP BY issue ORDER BY issue
