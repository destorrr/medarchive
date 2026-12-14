"""Printable QR labels for boxes in the PostgreSQL application."""

from __future__ import annotations

import base64
import io
import uuid

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, case, func, literal, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Box, BoxCardMembership, Branch, Card, Location, User
from medarchive.dependencies import get_pg_current_user, get_pg_session

router = APIRouter()

def _box_qr_data(box_id: uuid.UUID) -> str:
    """Stable, non-PII QR payload; reprinting always produces the same value."""
    return f"MEDARCHIVE:BOX:{box_id}"


def _qr_data_uri(payload: str) -> str:
    image = qrcode.make(payload)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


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
    entries = literal(None)
    if register:
        entries = case((scope, (
            select(func.jsonb_agg(aggregate_order_by(
                func.jsonb_build_array(Card.card_number, Card.full_name),
                Card.full_name, Card.card_number, Card.id,
            )))
            .select_from(BoxCardMembership)
            .join(Card, Card.id == BoxCardMembership.card_id)
            .where(BoxCardMembership.box_id == Box.id, BoxCardMembership.removed_at.is_(None))
            .correlate(Box).scalar_subquery()
        )))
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
    payload = _box_qr_data(box.id)
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_box_label.html",
        headers={"Cache-Control": "private, no-store"},
        context=dict(number=box.box_number, origin=origin, register=register, cards=cards or [],
                     year=box.service_year if box.packing_mode == "initial" else None,
                     qr_payload=None if register else payload,
                     qr_data_uri=None if register else _qr_data_uri(payload)),
    )
