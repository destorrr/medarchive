"""I09 current role-home and management queue read models."""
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
