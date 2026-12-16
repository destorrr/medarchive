"""Printable labels and registers for boxes in the PostgreSQL application."""

from __future__ import annotations

import hmac
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, case, func, literal, select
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
        ordered = aggregate_order_by(
            func.jsonb_build_array(BoxCardMembership.id, Card.card_number, Card.full_name),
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
                     year=box.service_year if box.packing_mode == "initial" else None),
    )
