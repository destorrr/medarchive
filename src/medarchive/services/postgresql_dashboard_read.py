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
              AND sb.received_at IS NULL) AS incoming,
          (SELECT count(*) FROM boxes b JOIN locations l ON l.id=b.current_location_id
            WHERE l.kind='archive' AND b.status='active' AND b.current_shipment_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM box_placements p WHERE p.box_id=b.id
                AND p.removed_at IS NULL)) AS unplaced,
          (SELECT count(*) FROM archive_requests WHERE status IN ('submitted','processing')) AS requests,
          (SELECT count(*) FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
            JOIN locations f ON f.id=s.from_location_id JOIN locations t ON t.id=s.to_location_id
            WHERE f.kind='archive' AND t.kind='central_office'
              AND s.status IN ('in_transit','partially_received')
              AND sc.received_at IS NULL) AS awaiting_co
    """))).mappings().one()
    return dict(row)


async def movement_series(session, days=7, route="all", *, as_of=None):
    """Count effective manifest facts, not repeated events, in UTC calendar buckets."""
    if days not in (7, 30) or route not in ("all", "branch_archive", "co_archive"):
        raise ValueError("Недопустимый фильтр аналитики")
    now = as_of or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), timezone.utc)
    rows = (await session.execute(text("""
        WITH facts AS (
            SELECT sb.received_at AS happened, 'boxes' AS metric
            FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
            JOIN locations f ON f.id=s.from_location_id
            JOIN locations t ON t.id=s.to_location_id
            WHERE t.kind='archive' AND f.kind IN ('branch','central_office')
              AND (:route='all' OR (:route='branch_archive' AND f.kind='branch')
                   OR (:route='co_archive' AND f.kind='central_office'))
            UNION ALL
            SELECT s.handed_over_at, 'issued'
            FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
            JOIN locations f ON f.id=s.from_location_id
            JOIN locations t ON t.id=s.to_location_id
            WHERE f.kind='archive' AND t.kind='central_office'
              AND sc.request_item_id IS NOT NULL AND :route<>'branch_archive'
            UNION ALL
            SELECT sc.received_at, 'received'
            FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
            JOIN locations f ON f.id=s.from_location_id
            JOIN locations t ON t.id=s.to_location_id
            WHERE f.kind='archive' AND t.kind='central_office'
              AND sc.request_item_id IS NOT NULL AND :route<>'branch_archive'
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
    metrics = [("boxes", "Принято архивом, коробок")]
    if route != "branch_archive":
        metrics += [("issued", "Передано архивом, карт"),
                    ("received", "Получено ЦО, карт")]
    series = []
    for key, label in metrics:
        values = [b[key] for b in buckets]
        maximum = max(values, default=0) or 1
        series.append({"label": label, "total": sum(values),
                       "points": [{"label": b["label"], "count": b[key],
                                   "height": round(100*b[key]/maximum)}
                                  for b in buckets]})
    return series
