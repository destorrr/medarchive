"""Box labels, box registers and archive issue registers."""

from __future__ import annotations

import hmac
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, case, func, literal, select, text
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Box, BoxCardMembership, Branch, Card, Location, User
from medarchive.dependencies import get_pg_current_user, get_pg_session

router = APIRouter()

@router.get("/boxes/{box_id}/register", name="box_register")
@router.get("/boxes/{box_id}/label")
async def box_label_page(
    box_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_pg_current_user),
    session: AsyncSession = Depends(get_pg_session),
):
    register = request.scope["route"].name == "box_register"
    if user.role in ("archive", "central_office"):
        scope = Location.kind == user.role
    elif user.role == "branch" and user.branch_id:
        scope = and_(Location.kind == "branch", Location.branch_id == user.branch_id)
    elif user.role == "admin" and not register:
        scope = literal(True)
    else:
        raise HTTPException(status_code=403, detail="Нет доступа к печатной форме")

    # Read custody and active membership in one snapshot, without locking packing.
    # Include membership identity even for identical copies and for labels.
    # Only an opaque comparison token leaves the server for these IDs.
    members = select(BoxCardMembership).where(
        BoxCardMembership.box_id == Box.id, BoxCardMembership.removed_at.is_(None)
    ).correlate(Box)
    if register:
        members = members.join(Card, Card.id == BoxCardMembership.card_id)
        fields = (BoxCardMembership.id, Card.card_number, Card.full_name)
        ordered = aggregate_order_by(
            case((Box.packing_mode == "mixed", func.jsonb_build_array(*fields, Card.service_year)),
                 else_=func.jsonb_build_array(*fields)),
            Card.full_name, Card.card_number, Card.id,
        )
    else:
        ordered = aggregate_order_by(BoxCardMembership.id, BoxCardMembership.id)
    entries = case((scope, members.with_only_columns(func.jsonb_agg(ordered)).scalar_subquery()))
    result = (await session.execute(
        select(Box, Branch.name, scope, entries)
        .join(Location, Location.id == Box.current_location_id)
        .outerjoin(Branch, Branch.id == Box.origin_branch_id)
        .where(Box.id == box_id, Box.status == "active", Location.is_active.is_(True),
               Box.current_shipment_id.is_(None))
    )).first()
    if result is None:
        raise HTTPException(status_code=404, detail="Активная коробка не найдена")
    box, origin, allowed, cards = result
    if not allowed:
        raise HTTPException(status_code=403, detail="Нет доступа к печатной форме")
    revision = hmac.digest(
        request.app.state.config.effective_secret_key.encode(),
        json.dumps(["box-print", str(box_id), str(user.id), cards]).encode(), "sha256",
    ).hex()
    back = {
        "branch": f"/packing?box_id={box_id}",
        "central_office": f"/central/packing?box_id={box_id}",
        "archive": f"/storage?box_id={box_id}",
        "admin": f"/history/box/{box_id}",
    }[user.role]
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_box_label.html",
        headers={"Cache-Control": "private, no-store"},
        context=dict(number=box.box_number, origin=origin, register=register, revision=revision, back=back,
                     cards=[row[1:] for row in cards or []] if register else [],
                     mixed=register and box.packing_mode == "mixed",
                     year=box.service_year if box.packing_mode == "initial" else None),
    )


@router.get("/shipments/{shipment_id}/register")
async def issue_register(
    shipment_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_pg_current_user),
    session: AsyncSession = Depends(get_pg_session),
):
    """The dispatching archive prints the draft. The receiving unit can reprint after acceptance."""
    if user.role not in ("archive", "branch", "central_office"):
        raise HTTPException(403)
    row = (await session.execute(text("""
        SELECT s.shipment_number, r.request_number, r.id, src.name AS sender,
               coalesce(b.name,dst.name) AS recipient, s.status,
               CASE WHEN s.status='draft' THEN src.kind=:role AND src.is_active
                    ELSE dst.kind=:role AND dst.branch_id IS NOT DISTINCT FROM :branch AND dst.is_active END AS allowed,
               jsonb_agg(jsonb_build_array(c.id,c.card_number,c.full_name) ORDER BY c.card_number,c.id) AS cards
        FROM shipments s JOIN archive_requests r ON r.id=s.request_id
        JOIN locations src ON src.id=s.from_location_id JOIN locations dst ON dst.id=s.to_location_id
        LEFT JOIN branches b ON b.id=dst.branch_id
        JOIN shipment_cards sc ON sc.shipment_id=s.id JOIN cards c ON c.id=sc.card_id
        WHERE s.id=:ship AND NOT s.boxed AND s.status IN ('draft','received')
        GROUP BY s.id,r.id,src.id,dst.id,b.id
    """), dict(ship=shipment_id, role=user.role, branch=user.branch_id))).mappings().one_or_none()
    if not row:
        raise HTTPException(404)
    if not row["allowed"]:
        raise HTTPException(403)
    revision = hmac.digest(
        request.app.state.config.effective_secret_key.encode(),
        json.dumps(["issue", str(shipment_id), str(user.id), dict(row)], default=str).encode(), "sha256",
    ).hex()
    back = (f"/requests/archive/grouped?selected_request={row['id']}" if row["status"] == "draft"
            else f"/shipments/{shipment_id}")
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_box_label.html",
        headers={"Cache-Control": "private, no-store"},
        context=dict(number=row["shipment_number"], issue=row, register=True, revision=revision, back=back,
                     cards=[card[1:] for card in row["cards"]]),
    )
