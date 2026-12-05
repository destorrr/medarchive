"""Read-only PostgreSQL shipment register and detail pages."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from urllib.parse import quote
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from medarchive.adapters.postgresql.models import (
    Box, Branch, Card, Courier, DomainEvent, Location, Shipment, ShipmentBox,
    ShipmentCard, User,
)
from medarchive.routers.date_filters import OptionalFilterDate
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services.postgresql_manifest import manifest_cards

from medarchive.services.postgresql_shipment_workflow import (
    PostgreSQLShipmentWorkflow, RECEIPT_CORRECTION_REASONS,
)

router = APIRouter()
archive_only = require_pg_role("archive")
shipment_reader = require_pg_role("branch", "central_office", "archive")

EVENT_LABELS = {
    "shipment.created": "Отправление создано",
    "shipment.draft_created": "Черновик создан",
    "shipment.draft_edited": "Состав черновика изменён",
    "shipment.cancelled": "Черновик отменён",
    "shipment.courier_changed": "Курьер изменён",
    "shipment.handed_over": "Передано курьеру",
    "shipment.exception_registered": "Зарегистрировано расхождение",
    "shipment.received": "Отправление принято",
    "shipment.reopened": "Отправление повторно открыто",
    "shipment.box_received": "Коробка принята",
    "shipment.box_receipt_corrected": "Приёмка коробки исправлена",
    "shipment.exception_resolved": "Инцидент разрешён",
}

STATUS_LABELS = {
    "draft": "Черновик", "in_transit": "В пути", "received": "Принято",
    "exception": "Инцидент", "cancelled": "Отменено",
    "partially_received": "Частично принято",
}


async def _courier_names_at_assignment(session: AsyncSession, shipment_ids):
    if not shipment_ids:
        return {}
    rows = await session.execute(
        select(DomainEvent.aggregate_id, DomainEvent.payload)
        .where(
            DomainEvent.aggregate_type == "shipment",
            DomainEvent.event_type.in_(("shipment.created", "shipment.handed_over")),
            DomainEvent.aggregate_id.in_(shipment_ids),
        )
        .order_by(DomainEvent.id)
    )
    names = {}
    for shipment_id, payload in rows:
        if payload.get("courier_full_name"):
            names[shipment_id] = payload["courier_full_name"]
    return names


async def _user_location(session: AsyncSession, user: User):
    if user.role == "branch":
        return await session.scalar(select(Location).where(
            Location.kind == "branch", Location.branch_id == user.branch_id,
            Location.is_active.is_(True),
        ))
    return await session.scalar(select(Location).where(
        Location.kind == user.role, Location.is_active.is_(True),
    ))


def _context(request: Request, user: User, location: Location, **extra):
    if user.role == "branch":
        role_label, menu = "Филиал", [
            ("/dashboard", "Панель управления"), ("/search", "Поиск"),
            ("/history", "Журнал движений"), ("/shipments", "Отправления"),
            ("/branch/receive", "Приёмка"), ("/packing", "Упаковка коробки"),
            ("/transfer", "Передача курьеру"),
        ]
    elif user.role == "central_office":
        role_label, menu = "Центральный офис", [
            ("/dashboard", "Панель управления"), ("/search", "Поиск"),
            ("/history", "Журнал движений"), ("/shipments", "Отправления"),
            ("/requests/new", "Запросить карты из архива"),
            ("/central/receive", "Приёмка"), ("/central/packing", "Упаковка"),
            ("/central/transfer", "Отправка"), ("/central/custody", "Внешнее хранение"),
        ]
    else:
        role_label, menu = "Архив", [
            ("/dashboard", "Панель управления"), ("/search", "Поиск"),
            ("/history", "Журнал движений"), ("/shipments", "Отправления"),
            ("/receive", "Приёмка"), ("/placement", "Размещение"),
            ("/requests", "Заявки ЦО"),
        ]
    initials = "".join(part[0] for part in (user.full_name or "").split()[:2]).upper()
    return {
        "request": request, "username": user.username, "user_login": user.username,
        "user_full_name": user.full_name or user.username,
        "user_initials": initials or user.username[:1].upper(),
        "user_branch": location.name, "user_role_pill": role_label,
        "role_label": role_label,
        "menu_items": [{"url": url, "label": label} for url, label in menu],
        **extra,
    }


def _visibility(location: Location):
    return or_(
        Shipment.from_location_id == location.id,
        (Shipment.to_location_id == location.id) & Shipment.status.notin_(("draft", "cancelled")),
    )


async def _department_name(session: AsyncSession, location: Location) -> str:
    if location.branch_id is not None:
        name = await session.scalar(select(Branch.name).where(Branch.id == location.branch_id))
        if name:
            return name
    return location.name


async def _manifest(session: AsyncSession, shipment: Shipment):
    box_rows = (await session.execute(
        select(Box, ShipmentBox.received_at).join(ShipmentBox, ShipmentBox.box_id == Box.id)
        .where(ShipmentBox.shipment_id == shipment.id).order_by(Box.box_number)
    )).all()
    card_rows = await manifest_cards(session, shipment)
    boxes = [{
        "box_number": box.box_number, "received_at": received_at,
        "cards": [{
            "card_number": card.card_number, "full_name": card.full_name,
        } for box_id, card in card_rows if box_id == box.id],
    } for box, received_at in box_rows]
    standalone = [{
        "card_number": card.card_number, "full_name": card.full_name,
    } for box_id, card in card_rows if box_id is None]
    return boxes, standalone, len(box_rows), len(card_rows)


@router.get("/shipments")
async def shipment_list(
    request: Request,
    status: str | None = None,
    register: Literal["all", "current", "history"] = "all",
    direction: Literal["all", "incoming", "outgoing"] | None = None,
    created_from: OptionalFilterDate = None,
    created_to: OptionalFilterDate = None,
    user: User = Depends(shipment_reader),
    session: AsyncSession = Depends(get_pg_session),
):
    location = await _user_location(session, user)
    if location is None:
        raise HTTPException(status_code=403, detail="Для пользователя не настроена активная локация")
    source = aliased(Location)
    destination = aliased(Location)
    box_count_query = select(func.count()).select_from(ShipmentBox).where(
        ShipmentBox.shipment_id == Shipment.id
    ).scalar_subquery()
    card_count_query = select(func.count()).select_from(ShipmentCard).where(
        ShipmentCard.shipment_id == Shipment.id
    ).scalar_subquery()
    query = (
        select(Shipment, source, destination, Courier, box_count_query, card_count_query)
        .join(source, source.id == Shipment.from_location_id)
        .join(destination, destination.id == Shipment.to_location_id)
        .join(Courier, Courier.id == Shipment.courier_id)
        .where(_visibility(location))
    )
    if direction is None:
        direction = "outgoing" if user.role in ("archive", "central_office") else "all"
    central_outgoing = user.role == "central_office"
    if central_outgoing:
        direction = "outgoing"
    if direction == "outgoing":
        query = query.where(Shipment.from_location_id == location.id)
    elif direction == "incoming":
        query = query.where(Shipment.to_location_id == location.id)
    archive_outgoing = user.role == "archive" and bool(await session.scalar(text(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='shipments' AND column_name='request_id')"
    )))
    if archive_outgoing:
        query = query.where(Shipment.from_location_id == location.id, text("shipments.request_id IS NOT NULL"))
        direction = "outgoing"
        if "register" not in request.query_params:
            register = "current"
        if register != "current":
            today = date.today()
            if "created_from" not in request.query_params:
                created_from = today - timedelta(days=6)
            if "created_to" not in request.query_params:
                created_to = today
        else:
            created_from = created_to = None
    terminal_statuses = ("received", "cancelled")
    if register == "current":
        query = query.where(Shipment.status.notin_(terminal_statuses))
    elif register == "history":
        query = query.where(Shipment.status.in_(terminal_statuses))
    if central_outgoing:
        query = query.where(destination.kind == "archive")
    if central_outgoing and status == "in_transit":
        query = query.where(Shipment.status.in_(("in_transit", "partially_received")))
    elif status in STATUS_LABELS:
        query = query.where(Shipment.status == status)
    if created_from:
        query = query.where(Shipment.created_at >= datetime.combine(created_from, time.min, timezone.utc))
    if created_to:
        query = query.where(Shipment.created_at <= datetime.combine(created_to, time.max, timezone.utc))
    rows = (await session.execute(
        query.order_by(Shipment.created_at.desc(), Shipment.shipment_number.desc())
        .limit(200)
    )).all()
    request_ids = {}
    request_numbers = {}
    if archive_outgoing and rows:
        request_rows = (await session.execute(text(
            "SELECT s.id,s.request_id,r.request_number FROM shipments s JOIN archive_requests r ON r.id=s.request_id WHERE s.id=ANY(CAST(:ids AS uuid[]))"
        ), {"ids": [row[0].id for row in rows]})).all()
        request_ids = {row[0]: row[1] for row in request_rows}
        request_numbers = {row[0]: row[2] for row in request_rows}
    items = []
    courier_names = await _courier_names_at_assignment(session, [row[0].id for row in rows])
    for shipment, origin, target, courier, box_count, card_count in rows:
        if box_count and not card_count:
            card_count = len(await manifest_cards(session, shipment))
        box_numbers = []
        if central_outgoing:
            box_numbers = list((await session.scalars(select(Box.box_number).join(ShipmentBox, ShipmentBox.box_id == Box.id).where(ShipmentBox.shipment_id == shipment.id).order_by(Box.box_number))).all())
        items.append({
            "box_numbers": box_numbers,
            "id": shipment.id, "number": shipment.shipment_number,
            "request_id": request_ids.get(shipment.id),
            "request_number": request_numbers.get(shipment.id),
            "source": await _department_name(session, origin), "destination": await _department_name(session, target),
            "courier": (courier.full_name if shipment.status == "draft" else courier_names.get(shipment.id, courier.full_name)), "status": shipment.status,
            "status_label": STATUS_LABELS[shipment.status],
            "created_at": shipment.created_at, "handed_over_at": shipment.handed_over_at,
            "received_at": shipment.received_at, "box_count": box_count or 0,
            "card_count": card_count or 0,
        })
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_shipments.html",
        context=_context(
            request, user, location, shipments=items, selected_status=status,
            created_from=created_from, created_to=created_to, register=register, direction=direction,
            show_period=user.role == "branch" or register == "history" or central_outgoing, archive_outgoing=archive_outgoing, central_outgoing=central_outgoing,
        ),
    )


@router.get("/shipments/{shipment_id}")
async def shipment_detail(
    shipment_id: uuid.UUID,
    request: Request,
    user: User = Depends(shipment_reader),
    session: AsyncSession = Depends(get_pg_session),
    error: str | None = None,
    message: str | None = None,
):
    location = await _user_location(session, user)
    if location is None:
        raise HTTPException(status_code=403, detail="Для пользователя не настроена активная локация")
    source, destination = aliased(Location), aliased(Location)
    row = await session.execute(
        select(Shipment, source, destination, Courier)
        .join(source, source.id == Shipment.from_location_id)
        .join(destination, destination.id == Shipment.to_location_id)
        .join(Courier, Courier.id == Shipment.courier_id)
        .where(Shipment.id == shipment_id, _visibility(location))
    )
    result = row.first()
    if result is None:
        raise HTTPException(status_code=404, detail="Отправление не найдено")
    shipment, origin, target, courier = result
    central_outgoing = user.role == "central_office" and origin.id == location.id and target.kind == "archive"
    boxes, standalone, box_count, card_count = await _manifest(session, shipment)
    timeline_rows = (await session.execute(
        select(DomainEvent, User)
        .outerjoin(User, User.id == DomainEvent.actor_user_id)
        .where(
            DomainEvent.aggregate_type == "shipment",
            DomainEvent.aggregate_id == shipment.id,
        )
        .order_by(DomainEvent.occurred_at, DomainEvent.id)
    )).all()
    latest_box_events = {event.payload.get("box_id"): event.id for event, _ in timeline_rows if event.event_type in ("shipment.box_received", "shipment.box_receipt_corrected")}
    corrected_ids = {event.correction_of_event_id for event, _ in timeline_rows if event.event_type == "shipment.box_receipt_corrected"}
    timeline = [{
        "id": event.id,
        "can_reconfirm": user.role == "archive" and target.id == location.id and event.event_type == "shipment.box_receipt_corrected" and latest_box_events.get(event.payload.get("box_id")) == event.id,
        "invalidated": event.id in corrected_ids,
        "can_correct": user.role == "archive" and target.id == location.id and event.event_type == "shipment.box_received" and event.id not in corrected_ids and latest_box_events.get(event.payload.get("box_id")) == event.id,
        "event_type": event.event_type, "event_label": EVENT_LABELS.get(event.event_type, event.event_type),
        "occurred_at": event.occurred_at,
        "actor": actor.full_name if actor else "Система", "payload": event.payload or {},
    } for event, actor in timeline_rows]
    courier_names = await _courier_names_at_assignment(session, [shipment.id])
    detail = {
        "id": shipment.id, "number": shipment.shipment_number,
        "source": await _department_name(session, origin), "destination": await _department_name(session, target),
        "courier": courier_names.get(shipment.id, courier.full_name),
        "status": shipment.status, "status_label": STATUS_LABELS[shipment.status],
        "created_at": shipment.created_at, "handed_over_at": shipment.handed_over_at,
        "received_at": shipment.received_at, "exception_at": shipment.exception_at,
        "exception_note": shipment.exception_note,
        "box_count": box_count, "card_count": card_count,
    }
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_shipment_detail.html",
        context=_context(
            request, user, location, shipment=detail, boxes=boxes,
            standalone_cards=standalone, timeline=timeline, error=error, success=message,
            correction_reasons=RECEIPT_CORRECTION_REASONS, command_key=uuid.uuid4,
            central_outgoing=central_outgoing,
            can_manage_draft=central_outgoing and shipment.status == "draft" and shipment.issued_by == user.id,
        ),
    )


@router.post("/shipments/{shipment_id}/correct-receipt")
async def correct_receipt(
    shipment_id: uuid.UUID,
    box_id: uuid.UUID = Form(...),
    original_event_id: int = Form(...),
    reason_code: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).correct_box_receipt(
            shipment_id=shipment_id, box_id=box_id, original_event_id=original_event_id,
            reason_code=reason_code, actor_id=user.id, command_id=command_id,
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse(url=f"/shipments/{shipment_id}?error=" +
            quote(str(exc) if isinstance(exc, ValueError) else "Исправление не сохранено", safe=""),
            status_code=303)
    return RedirectResponse(url=f"/shipments/{shipment_id}?message=" +
        quote("Исправление приёмки зафиксировано.", safe=""), status_code=303)


@router.post("/shipments/{shipment_id}/reconfirm-receipt")
async def reconfirm_receipt(
    shipment_id: uuid.UUID,
    box_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).reconfirm_box_receipt(
            shipment_id=shipment_id, box_id=box_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse(url=f"/shipments/{shipment_id}?error=" +
            quote(str(exc) if isinstance(exc, ValueError) else "Подтверждение не сохранено", safe=""),
            status_code=303)
    return RedirectResponse(url=f"/shipments/{shipment_id}?message=" +
        quote("Приёмка повторно подтверждена.", safe=""), status_code=303)
