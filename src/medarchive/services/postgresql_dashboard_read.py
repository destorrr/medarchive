"""I09 current role-home and management queue read models."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text


async def analytics_allowed(session, user):
    if not user.is_active:
        return False
    if user.role == "admin":
        return True
    if user.role not in ("archive", "central_office"):
        return False
    return bool(await session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM user_permissions
            WHERE user_id=:actor AND permission_code='dashboard_view')
    """), {"actor": user.id}))


async def queue_summary(session):
    row = (await session.execute(text("""
        SELECT
          (SELECT count(*) FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
            JOIN locations l ON l.id=s.to_location_id
            WHERE l.kind='archive' AND s.status IN ('in_transit','partially_received')
              AND EXISTS (SELECT FROM boxes x WHERE x.id=sb.box_id AND x.current_shipment_id=s.id)) AS incoming,
          (SELECT count(*) FROM boxes b JOIN locations l ON l.id=b.current_location_id
            WHERE l.kind='archive' AND b.status='active' AND b.current_shipment_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM box_placements p WHERE p.box_id=b.id
                AND p.removed_at IS NULL)) AS unplaced,
          (SELECT count(*) FROM archive_requests WHERE status IN ('submitted','processing')) AS requests,
          (SELECT count(*) FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
            JOIN locations f ON f.id=s.from_location_id JOIN locations t ON t.id=s.to_location_id
            WHERE f.kind IN ('archive','branch') AND t.kind='central_office'
              AND s.status IN ('in_transit','partially_received')
              AND EXISTS (SELECT FROM cards x WHERE x.id=sc.card_id AND x.current_shipment_id=s.id)) AS awaiting_co
    """))).mappings().one()
    return dict(row)


async def movement_series(session, days=7, route="all", *, as_of=None):
    """Count effective manifest facts, not repeated events, in UTC calendar buckets."""
    if days not in (7, 30) or route not in ("all", "branch_archive", "co_archive", "co_to_archive", "archive_co", "archive_branch", "branch_co"):
        raise ValueError("Недопустимый фильтр аналитики")
    now = as_of or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), timezone.utc)
    rows = (await session.execute(text("""
        WITH routes AS (
            SELECT s.id,s.boxed,s.handed_over_at,
                   CASE
                     WHEN f.kind='branch' AND t.kind='archive' THEN 'branch_archive'
                     WHEN f.kind='central_office' AND t.kind='archive' THEN 'co_to_archive'
                     WHEN f.kind='archive' AND t.kind='central_office' THEN 'archive_co'
                     WHEN f.kind='archive' AND t.kind='branch' THEN 'archive_branch'
                     WHEN f.kind='branch' AND t.kind='central_office' THEN 'branch_co'
                   END AS direction
            FROM shipments s JOIN locations f ON f.id=s.from_location_id
            JOIN locations t ON t.id=s.to_location_id WHERE s.handed_over_at IS NOT NULL
        ), selected AS (
            SELECT * FROM routes WHERE direction IS NOT NULL AND (:route='all' OR direction=:route
                OR (:route='co_archive' AND direction IN ('co_to_archive','archive_co')))
        ), receipts AS (
            SELECT sb.shipment_id,sb.box_id,
                   CASE WHEN s.boxed OR EXISTS (
                       SELECT FROM box_receipt_invalidations i
                       WHERE i.shipment_id=s.id AND i.box_id=sb.box_id
                   ) THEN (
                       SELECT max(e.occurred_at) FROM domain_events e
                       WHERE e.aggregate_type='shipment' AND e.aggregate_id=s.id
                         AND e.event_type='shipment.box_received' AND e.payload->>'box_id'=sb.box_id::text
                         AND NOT EXISTS (SELECT FROM box_receipt_invalidations i WHERE i.receipt_event_id=e.id)
                   ) ELSE sb.received_at END AS accepted
            FROM selected s JOIN shipment_boxes sb ON sb.shipment_id=s.id
        ), cargo AS (
            SELECT s.id,sc.card_id,s.handed_over_at, CASE WHEN sc.box_id IS NULL THEN sc.received_at
                                           ELSE r.accepted END AS accepted
            FROM selected s JOIN shipment_cards sc ON sc.shipment_id=s.id
            LEFT JOIN receipts r ON r.shipment_id=s.id AND r.box_id=sc.box_id
            UNION ALL
            -- Ordinary 0068 handovers stored membership only in per-card events.
            SELECT DISTINCT s.id,e.aggregate_id,s.handed_over_at, r.accepted
            FROM selected s JOIN receipts r ON r.shipment_id=s.id
            JOIN domain_events e ON e.aggregate_type='card' AND e.event_type='card.shipment_handed_over'
              AND e.payload->>'shipment_id'=s.id::text AND e.payload->>'box_id'=r.box_id::text
            WHERE NOT s.boxed AND NOT EXISTS (
                SELECT FROM shipment_cards sc WHERE sc.shipment_id=s.id AND sc.card_id=e.aggregate_id)
        ), facts AS (
            SELECT accepted AS happened, 'boxes' AS metric FROM receipts
            UNION ALL SELECT handed_over_at, 'issued' FROM cargo
            UNION ALL SELECT accepted, 'received' FROM cargo
            UNION ALL
            SELECT e.occurred_at, CASE WHEN e.event_type='shipment.box_counted'
                THEN 'mismatches' ELSE 'corrections' END
            FROM selected s JOIN domain_events e ON e.aggregate_type='shipment' AND e.aggregate_id=s.id
            WHERE e.event_type='shipment.box_receipt_corrected'
               OR (e.event_type='shipment.box_counted' AND e.payload->>'accepted'='false')
        )
        SELECT (happened AT TIME ZONE 'UTC')::date AS day, metric, count(*) AS amount
        FROM facts WHERE happened >= :start AND happened <= :now
        GROUP BY day,metric
    """), {"route": route, "start": start, "now": now})).mappings().all()
    counts = {(r["day"], r["metric"]): r["amount"] for r in rows}
    # 7 days: daily; 30 days: successive seven-day intervals starting at
    # selected period boundary, final interval contains the remaining days.
    step = 1 if days == 7 else 7
    buckets = []
    for offset in range(0, days, step):
        dates = [start.date() + timedelta(days=i)
                 for i in range(offset, min(offset + step, days))]
        label = dates[0].strftime("%d.%m")
        if len(dates) > 1:
            label += "–" + dates[-1].strftime("%d.%m")
        buckets.append({"label": label, **{
            key: sum(counts.get((d, key), 0) for d in dates)
            for key in ("boxes", "issued", "received")
        }})
    metrics = [
        ("boxes", "Принято архивом, коробок" if route in ("branch_archive", "co_to_archive") else "Принято коробок"),
        ("issued", "Передано архивом, карт" if route.startswith("archive_") else "Передано карт"),
        ("received", "Получено карт"),
    ]
    series = []
    for key, label in metrics:
        values = [b[key] for b in buckets]
        maximum = max(values, default=0) or 1
        series.append({"label": label, "total": sum(values),
                       "points": [{"label": b["label"], "count": b[key],
                                   "height": round(100*b[key]/maximum)}
                                  for b in buckets]})
    for metric in ("mismatches", "corrections"):
        series[0][metric] = sum(value for (_, key), value in counts.items() if key == metric)
    return series


async def storage_rows(session, *, section="", shelf="", number="", placement="all", sort="number", search_cards=False):
    """One authorized archive inventory projection for table and visual modes."""
    if placement not in ("all", "placed", "unplaced") or sort not in ("number", "count"):
        raise ValueError("Недопустимый фильтр хранения")
    rows = (await session.execute(text("""
        SELECT b.id, b.box_number, p.id AS placement_id, sh.section_name, sh.shelf_name,
               p.placed_at, COALESCE(m.card_count,0) AS card_count
        FROM boxes b JOIN locations l ON l.id=b.current_location_id
        LEFT JOIN box_placements p ON p.box_id=b.id AND p.removed_at IS NULL
        LEFT JOIN archive_shelves sh ON sh.id=p.shelf_id
        LEFT JOIN LATERAL (
            SELECT count(*) AS card_count FROM box_card_memberships cm
            WHERE cm.box_id=b.id AND cm.removed_at IS NULL
        ) m ON true
        WHERE l.kind='archive' AND l.is_active AND b.status='active'
          AND b.current_shipment_id IS NULL
          AND (:section='' OR sh.section_name=:section)
          AND (:shelf='' OR sh.shelf_name=:shelf)
          AND (:number='' OR strpos(lower(b.box_number),lower(:number))>0
            OR (:search_cards AND (strpos(lower(coalesce(sh.section_name,'') || ' / ' || coalesce(sh.shelf_name,'')),lower(:number))>0 OR EXISTS (
                SELECT 1 FROM box_card_memberships cm
                JOIN cards c ON c.id=cm.card_id WHERE cm.box_id=b.id AND cm.removed_at IS NULL
                AND (strpos(lower(c.card_number),lower(:number))>0 OR strpos(lower(c.full_name),lower(:number))>0)
            ))))
          AND (:placement='all' OR (:placement='placed' AND p.id IS NOT NULL)
                                OR (:placement='unplaced' AND p.id IS NULL))
        ORDER BY CASE WHEN :sort='count' THEN COALESCE(m.card_count,0) END DESC,
                 b.box_number,b.id
    """), {"section":section,"shelf":shelf,"number":number.strip(),
            "placement":placement,"sort":sort,"search_cards":search_cards})).mappings().all()
    return [dict(row) for row in rows]


async def storage_detail(session, box_id):
    """Reauthorize the box independently of list filters."""
    box = (await session.execute(text("""
        SELECT b.id,b.box_number,p.id AS placement_id,sh.section_name,sh.shelf_name,
               (p.id IS NULL AND NOT EXISTS (SELECT 1 FROM box_card_memberships m WHERE m.box_id=b.id AND m.removed_at IS NULL)
                AND NOT EXISTS (SELECT 1 FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id WHERE sb.box_id=b.id AND EXISTS (SELECT FROM boxes x WHERE x.id=sb.box_id AND x.current_shipment_id=s.id) AND s.status IN ('draft','in_transit','partially_received','exception'))) AS can_write_off
        FROM boxes b JOIN locations l ON l.id=b.current_location_id
        LEFT JOIN box_placements p ON p.box_id=b.id AND p.removed_at IS NULL
        LEFT JOIN archive_shelves sh ON sh.id=p.shelf_id
        WHERE b.id=:id AND b.status='active' AND l.kind='archive'
          AND l.is_active AND b.current_shipment_id IS NULL
    """), {"id":box_id})).mappings().one_or_none()
    if box is None:
        return None
    cards = (await session.execute(text("""
        SELECT c.id,c.card_number,c.full_name,c.date_of_birth,c.service_year,
               (SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin_branch_name,
               EXISTS (SELECT 1 FROM archive_request_items i WHERE i.card_id=c.id AND i.reservation_active) AS reserved
        FROM box_card_memberships m
        JOIN cards c ON c.id=m.card_id
        WHERE m.box_id=:id AND m.removed_at IS NULL
        ORDER BY c.full_name,c.card_number
    """), {"id":box_id})).mappings().all()
    cycles = (await session.execute(text("""
        SELECT bc.id,bc.cycle_number,bc.started_at,bc.ended_at,
               (SELECT count(*) FROM box_card_memberships m WHERE m.box_cycle_id=bc.id) AS member_count
        FROM box_cycles bc WHERE bc.box_id=:id ORDER BY bc.cycle_number DESC
    """), {"id":box_id})).mappings().all()
    membership = await box_membership_history(session, box_id)
    return {"box":dict(box),"cards":cards,"cycles":cycles,"membership":membership}


# Management drilldowns expose only operational identifiers, no patient data.
QUEUE_SQL = {
    "incoming": """
        SELECT s.shipment_number::text AS reference, b.box_number AS detail,
               f.name AS source, t.name AS destination
        FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
        JOIN boxes b ON b.id=sb.box_id JOIN locations f ON f.id=s.from_location_id
        JOIN locations t ON t.id=s.to_location_id
        WHERE t.kind='archive' AND s.status IN ('in_transit','partially_received')
          AND EXISTS (SELECT FROM boxes x WHERE x.id=sb.box_id AND x.current_shipment_id=s.id)
    """,
    "unplaced": """
        SELECT b.box_number AS reference, 'Без размещения' AS detail,
               l.name AS source, NULL::text AS destination
        FROM boxes b JOIN locations l ON l.id=b.current_location_id
        WHERE l.kind='archive' AND b.status='active' AND b.current_shipment_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM box_placements p WHERE p.box_id=b.id
            AND p.removed_at IS NULL)
    """,
    "requests": """
        SELECT r.id::text AS reference, r.status AS detail,
               (SELECT name FROM locations WHERE id=r.requester_location_id) AS source, 'Архив' AS destination
        FROM archive_requests r WHERE r.status IN ('submitted','processing')
    """,
    "awaiting_co": """
        SELECT s.shipment_number::text AS reference, 'Медицинская карта' AS detail,
               f.name AS source,t.name AS destination
        FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
        JOIN locations f ON f.id=s.from_location_id JOIN locations t ON t.id=s.to_location_id
        WHERE f.kind IN ('archive','branch') AND t.kind='central_office'
          AND s.status IN ('in_transit','partially_received') AND EXISTS (SELECT FROM cards x WHERE x.id=sc.card_id AND x.current_shipment_id=s.id)
    """,
}


async def queue_detail(session, queue, page=1):
    if queue not in QUEUE_SQL:
        raise ValueError("Недопустимая очередь")
    sql = QUEUE_SQL[queue]
    total = int(await session.scalar(text("SELECT count(*) FROM ("+sql+") q")) or 0)
    rows = (await session.execute(text(
        "SELECT * FROM ("+sql+") q ORDER BY reference,detail,source,destination LIMIT 50 OFFSET :offset"
    ), {"offset": (max(1,page)-1)*50})).mappings().all()
    return total, rows


async def box_membership_history(session, box_id):
    return (await session.execute(text("""
        SELECT m.box_cycle_id AS cycle_id,c.card_number,c.service_year,br.name AS origin,m.added_at,m.removed_at,
               a.full_name AS added_by,r.full_name AS removed_by
        FROM box_card_memberships m
        JOIN cards c ON c.id=m.card_id JOIN branches br ON br.id=c.origin_branch_id
        LEFT JOIN users a ON a.id=m.added_by LEFT JOIN users r ON r.id=m.removed_by
        WHERE m.box_id=:id ORDER BY m.added_at,m.id
    """), {"id":box_id})).mappings().all()
