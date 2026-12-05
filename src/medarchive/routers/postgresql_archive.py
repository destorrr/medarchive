"""PostgreSQL archive receiving, storage and request fulfilment pages."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    ArchiveRequest,
    ArchiveShelf,
    Box,
    BoxCardMembership,
    BoxCycle,
    BoxPlacement,
    Card,
    CardPlacement,
    Courier,
    DomainEvent,
    Location,
    Shipment,
    ShipmentBox,
    ShipmentCard,
    User,
)
from medarchive.routers.date_filters import OptionalFilterDate
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from medarchive.services.postgresql_receive_queries import exception_shipments
from medarchive.services.postgresql_manifest import manifest_cards


router = APIRouter()
archive_only = require_pg_role("archive")
central_only = require_pg_role("central_office")


async def _archive_location(session: AsyncSession) -> Location | None:
    return await session.scalar(
        select(Location).where(
            Location.kind == "archive", Location.is_active.is_(True)
        )
    )


def _archive_context(request: Request, user: User, **extra) -> dict:
    initials = "".join(part[0] for part in (user.full_name or "").split()[:2]).upper()
    if not initials:
        initials = user.username[:1].upper()
    context = {
        "request": request,
        "command_key": uuid.uuid4,
        "username": user.username,
        "user_login": user.username,
        "user_full_name": user.full_name or user.username,
        "user_initials": initials,
        "user_branch": "Архив",
        "user_role_pill": "Архив",
        "role_label": "Архив",
        "menu_items": [
            {"url": "/dashboard", "label": "Панель управления"},
            {"url": "/search", "label": "Поиск"},
            {"url": "/history", "label": "Журнал движений"},
            {"url": "/shipments", "label": "Отправления"},
            {"url": "/receive", "label": "Приёмка"},
            {"url": "/placement", "label": "Размещение"},
            {"url": "/storage", "label": "Хранение"},
            {"url": "/requests", "label": "Заявки ЦО"},
        ],
    }
    context.update(extra)
    return context


async def _render_page(
    request: Request, user: User, session: AsyncSession, template: str, **extra
):
    context = _archive_context(request, user, **extra)
    return request.app.state.templates.TemplateResponse(
        request=request, name=template, context=context
    )


@router.get("/receive")
async def receive_page(
    request: Request,
    selected_shipment: uuid.UUID | None = None,
    message: str | None = None,
    error: str | None = None,
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    archive = await _archive_location(session)
    mode = request.query_params.get("mode", "active")
    if mode not in ("active", "done", "all"):
        mode = "active"
    today = date.today()
    created_from = request.query_params.get("created_from", (today - timedelta(days=6)).isoformat())
    created_to = request.query_params.get("created_to", today.isoformat())
    incoming = []
    incidents = await exception_shipments(session, archive.id) if archive is not None else []
    if archive is not None:
        shipment_scope = Shipment.status.in_(("in_transit", "partially_received"))
        if not selected_shipment and mode != "active":
            shipment_scope = Shipment.status.in_(("received",) if mode == "done" else ("in_transit", "partially_received", "received"))
            for raw, lower in ((created_from, True), (created_to, False)):
                if raw:
                    try:
                        boundary = datetime.combine(date.fromisoformat(raw), time.min if lower else time.max, timezone.utc)
                        shipment_scope = shipment_scope & (Shipment.created_at >= boundary if lower else Shipment.created_at <= boundary)
                    except ValueError:
                        pass
        if selected_shipment:
            shipment_scope = (Shipment.id == selected_shipment) & Shipment.status.in_(
                ("in_transit", "partially_received", "received")
            )
        rows = (
            await session.execute(
                select(Shipment, Location, Courier)
                .join(Location, Location.id == Shipment.from_location_id)
                .join(Courier, Courier.id == Shipment.courier_id)
                .where(
                    Shipment.to_location_id == archive.id,
                    shipment_scope,
                )
                .order_by(Shipment.handed_over_at, Shipment.shipment_number)
            )
        ).all()
        for shipment, source, courier in rows:
            box_count = int(
                await session.scalar(
                    select(func.count()).select_from(ShipmentBox).where(
                        ShipmentBox.shipment_id == shipment.id
                    )
                ) or 0
            )
            manifest_rows = await manifest_cards(session, shipment)
            card_count = len(manifest_rows)
            boxes = list((
                await session.execute(
                    select(Box, ShipmentBox.received_at)
                    .join(ShipmentBox, ShipmentBox.box_id == Box.id)
                    .where(ShipmentBox.shipment_id == shipment.id)
                    .order_by(Box.box_number)
                )
            ).all())
            manifest_boxes = []
            for box, received_at in boxes:
                members = [
                    {"card_number": card.card_number, "full_name": card.full_name}
                    for box_id, card in manifest_rows if box_id == box.id
                ]
                manifest_boxes.append({
                    "id": box.id,
                    "received": received_at is not None,
                    "box_number": box.box_number,
                    "cards": members,
                })
            standalone_cards = [
                {"card_number": card.card_number, "full_name": card.full_name}
                for box_id, card in manifest_rows if box_id is None
            ]
            discrepancies = (await session.execute(text("""
                SELECT d.id, d.kind, b.box_number, d.recorded_at, u.full_name,
                       EXISTS (SELECT 1 FROM domain_events e WHERE e.aggregate_id=d.shipment_id
                         AND e.event_type='shipment.discrepancy_resolved'
                         AND e.payload->>'discrepancy_id'=d.id::text) AS resolved
                FROM shipment_discrepancies d
                LEFT JOIN boxes b ON b.id = coalesce(d.expected_box_id, d.observed_box_id)
                JOIN users u ON u.id = d.recorded_by
                WHERE d.shipment_id = :sid ORDER BY d.recorded_at
            """), {"sid": shipment.id})).mappings().all()
            from medarchive.routers.postgresql_shipments import _department_name
            incoming.append({
                "discrepancies": discrepancies,
                "id": shipment.id,
                "number": shipment.shipment_number,
                "source": await _department_name(session, source),
                "courier": courier.full_name,
                "handed_over_at": shipment.handed_over_at,
                "created_at": shipment.created_at,
                "received_at": shipment.received_at,
                "box_count": box_count,
                "card_count": card_count,
                "boxes": manifest_boxes,
                "standalone_cards": standalone_cards,
            })
    if selected_shipment and not incoming:
        raise HTTPException(404)
    if selected_shipment:
        event_rows = (await session.execute(
            select(DomainEvent, User.full_name).outerjoin(User, User.id == DomainEvent.actor_user_id).where(
                DomainEvent.aggregate_type == "shipment",
                DomainEvent.aggregate_id == selected_shipment,
            ).order_by(DomainEvent.occurred_at.desc(), DomainEvent.id.desc())
        )).all()
        box_numbers = {str(b["id"]): b["box_number"] for b in incoming[0]["boxes"]}
        events = []
        for event, actor in event_rows:
            payload = event.payload or {}
            label = {
                "shipment.created": "Создано отправление",
                "shipment.draft_created": "Создан черновик",
                "shipment.handed_over": "Передано курьеру",
                "shipment.received": "Отправление принято",
                "shipment.box_received": "Принята коробка",
                "shipment.discrepancy_recorded": "Расхождение зафиксировано",
                "shipment.discrepancy_resolved": "Расхождение обработано",
            }.get(event.event_type, event.event_type)
            if event.event_type == "shipment.box_received":
                number = payload.get("box_number") or box_numbers.get(str(payload.get("box_id")))
                if number:
                    label += " " + number
            events.append(dict(timestamp=event.occurred_at, actor=payload.get("actor_name") or actor or "Система", label=label))
        return await _render_page(
            request, user, session, "postgresql_receive_detail.html",
            shipment=incoming[0], events=events, error=error, success=message, command_key=uuid.uuid4,
        )
    return await _render_page(
        request, user, session, "postgresql_receive.html",
        incoming=incoming, incidents=incidents, mode=mode, created_from=created_from, created_to=created_to,
        error=error, success=message, command_key=uuid.uuid4,
    )


@router.post("/receive/discrepancy/resolve")
async def resolve_discrepancy(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    discrepancy_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        shipment = await PostgreSQLShipmentWorkflow(session).resolve_box_discrepancy(
            shipment_id=shipment_id, discrepancy_id=discrepancy_id, actor_id=user.id, command_id=command_id
        )
        message = "Отправление принято полностью." if shipment.status == "received" else "Отметка снята. Теперь можно подтвердить приёмку коробки."
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await receive_page(request, error=str(exc) if isinstance(exc, ValueError)
                                  else "Не удалось обработать расхождение.", user=user, session=session)
    return RedirectResponse(url=f"/receive?selected_shipment={shipment_id}&message=" + quote(message, safe=""), status_code=303)


@router.post("/receive/discrepancy")
async def record_discrepancy(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    kind: str = Form(...),
    box_id: uuid.UUID | None = Form(None),
    box_number: str = Form(""),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        if kind == "extra_box":
            number = (box_number or "").strip()
            if not number:
                raise ValueError("Укажите номер коробки вне состава отправления")
            box_id = await session.scalar(select(Box.id).where(Box.box_number == number))
            if box_id is None:
                raise ValueError("Коробка с таким номером не найдена")
        if box_id is None and kind != "extra_box":
            raise ValueError("Коробка не найдена")
        await PostgreSQLShipmentWorkflow(session).record_box_discrepancy(
            shipment_id=shipment_id, box_id=box_id, kind=kind, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await receive_page(request, error=str(exc) if isinstance(exc, ValueError)
                                  else "Не удалось сохранить расхождение.", user=user, session=session)
    return RedirectResponse(url=f"/receive?selected_shipment={shipment_id}&message=" + quote("Расхождение зафиксировано.", safe=""), status_code=303)


@router.post("/receive/box")
async def receive_box(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    box_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        shipment = await PostgreSQLShipmentWorkflow(session).receive_box(
            shipment_id=shipment_id, box_id=box_id, actor_id=user.id, command_id=command_id
        )
        message = "Отправление принято полностью." if shipment.status == "received" else "Коробка принята."
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        user_id = user.id
        user = await session.get(User, user_id)
        return await receive_page(request, error=str(exc) if isinstance(exc, ValueError)
                                  else "Приёмка заблокирована ограничениями целостности.",
                                  user=user, session=session)
    return RedirectResponse(url=f"/receive?selected_shipment={shipment_id}&message={quote(message, safe='')}", status_code=303)


@router.post("/receive/confirm")
async def receive_confirm(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    confirmed: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if not confirmed:
        return await receive_page(
            request, error="Приёмка возможна только после проверки всего отправления целиком.",
            user=user, session=session,
        )
    try:
        shipment = await PostgreSQLShipmentWorkflow(session).receive(
            shipment_id=shipment_id, actor_id=user.id, command_id=command_id
        )
        number = shipment.shipment_number
        await session.commit()
    except ValueError as exc:
        user_id = user.id
        await session.rollback()
        user = await session.get(User, user_id)
        return await receive_page(
            request, error=str(exc), user=user, session=session
        )
    except IntegrityError:
        user_id = user.id
        await session.rollback()
        user = await session.get(User, user_id)
        return await receive_page(
            request,
            error="Приёмка заблокирована ограничениями целостности. Проверьте состав отправления.",
            user=user, session=session,
        )
    message = f"Отправление № {number} принято полностью."
    return RedirectResponse(
        url=f"/receive?message={quote(message, safe='')}", status_code=303
    )


@router.get("/placement")
async def placement_page(
    request: Request,
    selected_box: uuid.UUID | None = None,
    error: str | None = None,
    message: str | None = None,
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    archive = await _archive_location(session)
    boxes, cards, shelves, box_items = [], [], [], []
    if archive is not None:
        active_manifest_box = (
            select(ShipmentBox.box_id)
            .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
            .where(
                ShipmentBox.box_id == Box.id,
                Shipment.status.in_(("draft", "in_transit")),
            )
            .exists()
        )
        active_manifest_card = (
            select(ShipmentCard.card_id)
            .join(Shipment, Shipment.id == ShipmentCard.shipment_id)
            .where(
                ShipmentCard.card_id == Card.id,
                Shipment.status.in_(("draft", "in_transit")),
            )
            .exists()
        )
        active_box_placement = select(BoxPlacement.id).where(
            BoxPlacement.box_id == Box.id, BoxPlacement.removed_at.is_(None)
        ).exists()
        box_rows = (
            await session.execute(
                select(Box).where(
                    Box.current_location_id == archive.id,
                    Box.status == "active",
                    ~active_box_placement,
                    ~active_manifest_box,
                ).order_by(Box.box_number)
            )
        ).scalars().all()
        boxes = list(box_rows)

        active_card_placement = select(CardPlacement.id).where(
            CardPlacement.card_id == Card.id, CardPlacement.removed_at.is_(None)
        ).exists()
        active_membership = (
            select(BoxCardMembership.id)
            .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
            .where(
                BoxCardMembership.card_id == Card.id,
                BoxCardMembership.removed_at.is_(None),
                BoxCycle.ended_at.is_(None),
            )
            .exists()
        )
        cards = list((
            await session.scalars(
                select(Card).where(
                    Card.current_location_id == archive.id,
                    Card.status == "active",
                    ~active_card_placement,
                    ~active_membership,
                    ~active_manifest_card,
                ).order_by(Card.card_number)
            )
        ).all())
        shelves = list((
            await session.scalars(
                select(ArchiveShelf).where(ArchiveShelf.is_active.is_(True))
                .order_by(ArchiveShelf.section_name, ArchiveShelf.shelf_name)
            )
        ).all())
        for box in boxes:
            box_cards = list((
                await session.scalars(
                    select(Card)
                    .join(BoxCardMembership, BoxCardMembership.card_id == Card.id)
                    .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
                    .where(
                        BoxCycle.box_id == box.id,
                        BoxCycle.ended_at.is_(None),
                        BoxCardMembership.removed_at.is_(None),
                    ).order_by(Card.card_number)
                )
            ).all())
            box_items.append({"box": box, "cards": box_cards})

    placed_boxes = []
    placed_cards = []
    if archive is not None:
        placed_boxes = (
            await session.execute(
                select(Box, BoxPlacement, ArchiveShelf)
                .join(BoxPlacement, BoxPlacement.box_id == Box.id)
                .join(ArchiveShelf, ArchiveShelf.id == BoxPlacement.shelf_id)
                .where(
                    Box.current_location_id == archive.id,
                    BoxPlacement.removed_at.is_(None),
                ).order_by(Box.box_number)
            )
        ).all()
        placed_cards = (
            await session.execute(
                select(Card, CardPlacement, ArchiveShelf)
                .join(CardPlacement, CardPlacement.card_id == Card.id)
                .join(ArchiveShelf, ArchiveShelf.id == CardPlacement.shelf_id)
                .where(
                    Card.current_location_id == archive.id,
                    CardPlacement.removed_at.is_(None),
                ).order_by(Card.card_number)
            )
        ).all()
    target_storage = await _grouped_enabled(session)
    can_correct_placement = target_storage and bool(await session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM public.user_permissions
            WHERE user_id=:actor AND permission_code='placement_correct')
    """), {"actor": user.id}))
    storage_boxes = boxes + [row[0] for row in placed_boxes]
    focused_box = None
    if selected_box:
        focused_box = next((box for box in storage_boxes if box.id == selected_box), None)
        if focused_box is None:
            raise HTTPException(404)
        boxes = [box for box in boxes if box.id == selected_box]
        box_items = [item for item in box_items if item["box"].id == selected_box]
        placed_boxes = [row for row in placed_boxes if row[0].id == selected_box]
    storage_items = []
    for box in storage_boxes if focused_box is None else [focused_box]:
        members = list((await session.scalars(select(Card)
            .join(BoxCardMembership, BoxCardMembership.card_id == Card.id)
            .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
            .where(BoxCycle.box_id == box.id, BoxCycle.ended_at.is_(None),
                   BoxCardMembership.removed_at.is_(None))
            .order_by(Card.card_number))).all())
        storage_items.append({"box": box, "cards": members})
    return await _render_page(
        request, user, session, "postgresql_placement.html",
        storage_boxes=storage_boxes, storage_items=storage_items, target_storage=target_storage, command_key=uuid.uuid4,
        can_correct_placement=can_correct_placement, focused_box=focused_box,
        empty_box_ids={item["box"].id for item in storage_items if not item["cards"]},
        boxes=boxes, cards=cards, shelves=shelves, box_items=box_items,
        placed_boxes=placed_boxes, placed_cards=placed_cards,
        error=error, success=message,
    )


@router.post("/placement/repack")
async def repack_archive_cards(
    request: Request,
    source_box_id: uuid.UUID = Form(...),
    target_box_id: uuid.UUID | None = Form(None),
    return_storage: bool = Form(False),
    card_ids: list[uuid.UUID] = Form(default=[]),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).repack_archive_cards(
            source_box_id=source_box_id, target_box_id=target_box_id,
            card_ids=card_ids, actor_id=user.id, command_id=command_id,
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={source_box_id}&error=" + quote(str(exc) if isinstance(exc, ValueError) else "Перегруппировка заблокирована ограничениями целостности.", safe=""), status_code=303)
        return await placement_page(request, error=str(exc) if isinstance(exc, ValueError)
                                    else "Перегруппировка заблокирована.", user=user, session=session)
    if return_storage:
        return RedirectResponse(f"/storage?box_id={source_box_id}", status_code=303)
    return RedirectResponse("/placement?message=" + quote("Карты перемещены.", safe=""), status_code=303)


@router.post("/placement/add-card")
async def archive_add_card_to_internal_box(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).add_card_to_box(
            box_id=box_id, card_id=card_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(
            request, error="Не удалось изменить состав коробки.",
            user=user, session=session,
        )
    return RedirectResponse("/placement?message=Карта+добавлена+во+внутреннюю+коробку", status_code=303)


@router.post("/placement/remove-card-from-box")
async def archive_remove_card_from_internal_box(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).remove_card_from_box(
            box_id=box_id, card_id=card_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(
            request, error="Сначала снимите коробку с архивной полки.",
            user=user, session=session,
        )
    return RedirectResponse("/placement?message=Карта+извлечена+из+внутренней+коробки", status_code=303)


@router.post("/placement/new-internal-box")
async def create_internal_box(
    request: Request,
    card_ids: list[uuid.UUID] = Form(default=[]),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        archive = await _archive_location(session)
        if archive is None:
            raise ValueError("Архивная локация не настроена")
        box = await PostgreSQLShipmentWorkflow(session).create_box(
            location_id=archive.id, actor_id=user.id, card_ids=card_ids, command_id=command_id
        )
        number = box.box_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(
            request, error="Не удалось создать внутреннюю коробку. Проверьте выбранные карты.",
            user=user, session=session,
        )
    message = f"Внутренняя коробка {number} создана."
    return RedirectResponse(
        url=f"/placement?message={quote(message, safe='')}", status_code=303
    )


@router.post("/placement/box")
async def place_box(
    request: Request,
    box_id: uuid.UUID = Form(...),
    shelf_id: uuid.UUID = Form(...),
    return_storage: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLArchiveWorkflow(session).place_box(
            box_id=box_id, shelf_id=shelf_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(str(exc), safe=""), status_code=303)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote("Коробка уже размещена или полка занята.", safe=""), status_code=303)
        return await placement_page(
            request, error="Коробка уже размещена или полка занята.", user=user, session=session
        )
    if return_storage:
        return RedirectResponse(f"/storage?box_id={box_id}", status_code=303)
    return RedirectResponse("/placement?message=Коробка+размещена", status_code=303)


@router.post("/placement/correct-box")
async def correct_box_placement(
    request: Request,
    box_id: uuid.UUID = Form(...),
    shelf_id: uuid.UUID = Form(...),
    reason_code: str = Form(...),
    return_storage: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if not await session.scalar(text("SELECT to_regprocedure('public.medarchive_correct_placement(uuid,uuid,uuid,text)') IS NOT NULL")):
        raise HTTPException(404)
    try:
        await PostgreSQLArchiveWorkflow(session).correct_placement(
            box_id=box_id, shelf_id=shelf_id, actor_id=user.id, reason_code=reason_code, command_id=command_id,
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(str(exc) if isinstance(exc, ValueError) else "Исправление заблокировано.", safe=""), status_code=303)
        return await placement_page(request, error=str(exc) if isinstance(exc, ValueError)
                                    else "Исправление заблокировано.", user=user, session=session)
    if return_storage:
        return RedirectResponse(f"/storage?box_id={box_id}&message=" + quote("Размещение исправлено.", safe=""), status_code=303)
    return RedirectResponse("/placement?message=" + quote("Размещение исправлено.", safe=""), status_code=303)


@router.post("/placement/move-box")
async def move_box(
    request: Request,
    box_id: uuid.UUID = Form(...),
    shelf_id: uuid.UUID = Form(...),
    return_storage: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLArchiveWorkflow(session).move_box(
            box_id=box_id, shelf_id=shelf_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(str(exc) if isinstance(exc, ValueError) else "Перемещение заблокировано.", safe=""), status_code=303)
        return await placement_page(request, error=str(exc) if isinstance(exc, ValueError)
                                    else "Перемещение заблокировано.", user=user, session=session)
    if return_storage:
        return RedirectResponse(f"/storage?box_id={box_id}", status_code=303)
    return RedirectResponse("/placement?message=" + quote("Коробка перемещена.", safe=""), status_code=303)


@router.post("/placement/batch-boxes")
async def batch_place_boxes(
    request: Request,
    shelf_id: uuid.UUID = Form(...),
    box_ids: list[uuid.UUID] = Form(default=[]),
    operation: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        if operation not in ("place", "move"):
            raise ValueError("Неизвестная операция")
        await PostgreSQLArchiveWorkflow(session).batch_place_boxes(
            box_ids=box_ids, shelf_id=shelf_id, actor_id=user.id,
            move=operation == "move", command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(
            request, error=str(exc) if isinstance(exc, ValueError)
            else "Массовая операция заблокирована.", user=user, session=session,
        )
    return RedirectResponse("/placement?message=" + quote("Коробки обработаны.", safe=""), status_code=303)


@router.post("/placement/card")
async def place_card(
    request: Request,
    card_id: uuid.UUID = Form(...),
    shelf_id: uuid.UUID = Form(...),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(410, detail="Индивидуальное размещение карт больше не поддерживается")
    try:
        await PostgreSQLArchiveWorkflow(session).place_card(
            card_id=card_id, shelf_id=shelf_id, actor_id=user.id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(
            request, error="Карта уже размещена или полка занята.", user=user, session=session
        )
    return RedirectResponse("/placement?message=Карта+размещена", status_code=303)


@router.post("/placement/remove-box")
async def remove_box_from_shelf(
    request: Request,
    box_id: uuid.UUID = Form(...),
    return_storage: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLArchiveWorkflow(session).remove_box_from_shelf(
            box_id=box_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(str(exc), safe=""), status_code=303)
        return await placement_page(request, error=str(exc), user=user, session=session)
    if return_storage:
        return RedirectResponse(f"/storage?box_id={box_id}", status_code=303)
    return RedirectResponse("/placement?message=Коробка+снята+с+полки", status_code=303)


@router.post("/placement/write-off-box")
async def archive_write_off_box(
    request: Request, box_id: uuid.UUID = Form(...),
    return_storage: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only), session: AsyncSession = Depends(get_pg_session),
):
    try:
        box = await PostgreSQLShipmentWorkflow(session).write_off_box(box_id=box_id, actor_id=user.id, command_id=command_id)
        number = box.box_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(str(exc), safe=""), status_code=303)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote("Списание заблокировано ограничениями целостности.", safe=""), status_code=303)
        return await placement_page(request, error="Списание заблокировано ограничениями целостности.", user=user, session=session)
    if return_storage:
        return RedirectResponse("/storage?placement=unplaced", status_code=303)
    message = f"Пустая коробка {number} списана."
    return RedirectResponse(url=f"/placement?message={quote(message, safe='')}", status_code=303)


@router.post("/placement/remove-card")
async def remove_card_from_shelf(
    request: Request,
    card_id: uuid.UUID = Form(...),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(410, detail="Индивидуальное размещение карт больше не поддерживается")
    try:
        await PostgreSQLArchiveWorkflow(session).remove_card_from_shelf(
            card_id=card_id, actor_id=user.id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await placement_page(request, error=str(exc), user=user, session=session)
    return RedirectResponse("/placement?message=Карта+снята+с+полки", status_code=303)


@router.get("/requests")
async def archive_requests_page(
    request: Request,
    error: str | None = None,
    message: str | None = None,
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        return RedirectResponse("/requests/archive/grouped", status_code=303)
    rows = (
        await session.execute(
            select(ArchiveRequest, Card, User)
            .join(Card, Card.id == ArchiveRequest.card_id)
            .join(User, User.id == ArchiveRequest.requested_by)
            .where(ArchiveRequest.status.in_(("new", "in_progress")))
            .order_by(ArchiveRequest.created_at, ArchiveRequest.id)
        )
    ).all()
    requests = []
    for archive_request, card, requester in rows:
        membership_row = await session.execute(
            select(BoxCardMembership, Box, BoxPlacement)
            .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
            .join(Box, Box.id == BoxCycle.box_id)
            .outerjoin(
                BoxPlacement,
                (BoxPlacement.box_id == Box.id) & BoxPlacement.removed_at.is_(None),
            )
            .where(
                BoxCardMembership.card_id == card.id,
                BoxCardMembership.removed_at.is_(None),
                BoxCycle.ended_at.is_(None),
            ).limit(1)
        )
        membership = membership_row.first()
        placement = await session.scalar(
            select(CardPlacement).where(
                CardPlacement.card_id == card.id,
                CardPlacement.removed_at.is_(None),
            )
        )
        requests.append({
            "request": archive_request,
            "card": card,
            "requester": requester,
            "box": membership[1] if membership else None,
            "box_placement": membership[2] if membership else None,
            "card_placement": placement,
        })
    couriers = list((
        await session.scalars(
            select(Courier).where(Courier.is_active.is_(True)).order_by(Courier.full_name)
        )
    ).all())
    return await _render_page(
        request, user, session, "postgresql_requests.html",
        requests=requests, couriers=couriers, error=error, success=message,
    )


@router.post("/requests/not-found")
async def archive_request_not_found(
    request: Request,
    request_id: uuid.UUID = Form(...),
    note: str = Form(...),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(409, "Операция заменена целевым рабочим процессом")
    try:
        await PostgreSQLArchiveWorkflow(session).mark_not_found(
            request_id=request_id, actor_id=user.id, note=note
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await archive_requests_page(
            request, error=str(exc), user=user, session=session
        )
    return RedirectResponse("/requests?message=Заявка+закрыта%3A+карта+не+найдена", status_code=303)


@router.post("/requests/unpack-card")
async def unpack_requested_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(409, "Операция заменена целевым рабочим процессом")
    try:
        await PostgreSQLShipmentWorkflow(session).remove_card_from_box(
            box_id=box_id, card_id=card_id, actor_id=user.id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await archive_requests_page(
            request, error=str(exc), user=user, session=session
        )
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await archive_requests_page(
            request,
            error="Сначала снимите коробку с архивной полки.",
            user=user, session=session,
        )
    return RedirectResponse("/requests?message=Карта+извлечена+из+коробки", status_code=303)


@router.post("/requests/fulfill")
async def fulfill_archive_requests(
    request: Request,
    card_ids: list[uuid.UUID] = Form(...),
    courier_id: uuid.UUID = Form(...),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(409, "Операция заменена целевым рабочим процессом")
    try:
        archive = await _archive_location(session)
        central_office = await session.scalar(
            select(Location).where(
                Location.kind == "central_office", Location.is_active.is_(True)
            )
        )
        if archive is None or central_office is None:
            raise ValueError("Не настроены локации архива или центрального офиса")
        workflow = PostgreSQLShipmentWorkflow(session)
        shipment = await workflow.create_draft(
            from_location_id=archive.id,
            to_location_id=central_office.id,
            courier_id=courier_id,
            issued_by=user.id,
        )
        for card_id in card_ids:
            await workflow.add_standalone_card(
                shipment_id=shipment.id, card_id=card_id, actor_id=user.id
            )
        await workflow.hand_over(shipment_id=shipment.id, actor_id=user.id)
        number = shipment.shipment_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await archive_requests_page(
            request, error=str(exc), user=user, session=session
        )
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await archive_requests_page(
            request,
            error="Отправка заблокирована: проверьте полки, коробки и состав заявок.",
            user=user, session=session,
        )
    message = f"Отправление № {number} с отдельными картами передано курьеру."
    return RedirectResponse(
        url=f"/requests?message={quote(message, safe='')}", status_code=303
    )


def _central_requests_context(request: Request, user: User, **extra) -> dict:
    initials = "".join(part[0] for part in (user.full_name or "").split()[:2]).upper()
    if not initials:
        initials = user.username[:1].upper()
    context = {
        "request": request,
        "command_key": uuid.uuid4,
        "username": user.username,
        "user_login": user.username,
        "user_full_name": user.full_name or user.username,
        "user_initials": initials,
        "user_branch": "Центральный офис",
        "user_role_pill": "Центральный офис",
        "role_label": "Центральный офис",
        "menu_items": [
            {"url": "/dashboard", "label": "Панель управления"},
            {"url": "/search", "label": "Поиск"},
            {"url": "/history", "label": "Журнал движений"},
            {"url": "/shipments", "label": "Отправления"},
            {"url": "/requests/new", "label": "Запросить карты из архива"},
            {"url": "/central/receive", "label": "Приёмка"},
            {"url": "/central/packing", "label": "Упаковка"},
            {"url": "/central/transfer", "label": "Отправка"},
            {"url": "/central/custody", "label": "Внешнее хранение"},
        ],
    }
    context.update(extra)
    return context


@router.get("/requests/new")
async def central_archive_request_page(
    request: Request,
    query: str | None = None,
    error: str | None = None,
    message: str | None = None,
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        return RedirectResponse("/requests/grouped" + ("?query=" + quote(query, safe="") if query else ""), status_code=303)
    archive = await _archive_location(session)
    cards = []
    query = (query or "").strip()
    if archive is not None and query:
        active_request = (
            select(ArchiveRequest.id)
            .where(
                ArchiveRequest.card_id == Card.id,
                ArchiveRequest.status.in_(("new", "in_progress")),
            )
            .exists()
        )
        cards = list((
            await session.scalars(
                select(Card).where(
                    Card.current_location_id == archive.id,
                    Card.current_shipment_id.is_(None),
                    Card.status == "active",
                    or_(
                        Card.card_number.ilike(f"%{query}%"),
                        Card.full_name.ilike(f"%{query}%"),
                    ),
                    ~active_request,
                ).order_by(Card.card_number).limit(100)
            )
        ).all())
    context = _central_requests_context(
        request, user, query=query, cards=cards, error=error, success=message
    )
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_central_requests.html", context=context
    )


@router.post("/requests/create")
async def central_create_archive_requests(
    request: Request,
    card_ids: list[uuid.UUID] = Form(...),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(409, "Операция заменена целевым рабочим процессом")
    try:
        created = await PostgreSQLArchiveWorkflow(session).create_requests(
            card_ids=card_ids, actor_id=user.id
        )
        count = len(created)
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await central_archive_request_page(
            request, error=str(exc), user=user, session=session
        )
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await central_archive_request_page(
            request,
            error="Не удалось создать заявки: одна из карт уже запрошена или изменила местонахождение.",
            user=user, session=session,
        )
    message = f"Создано заявок: {count}."
    return RedirectResponse(
        url=f"/requests/new?message={quote(message, safe='')}", status_code=303
    )

@router.post("/receive/resolve")
async def receive_resolve(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    confirmed: bool = Form(False),
    resolution_note: str = Form(...),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if await _grouped_enabled(session):
        raise HTTPException(409, "Операция заменена целевым рабочим процессом")
    if not confirmed:
        return await receive_page(request, error="Подтвердите проверку полного состава отправления.", user=user, session=session)
    if not resolution_note.strip():
        return await receive_page(request, error="Укажите результат проверки отправления", user=user, session=session)
    user_id = user.id
    try:
        shipment = await PostgreSQLShipmentWorkflow(session).resolve_exception(
            shipment_id=shipment_id, actor_id=user.id, resolution_note=resolution_note,
        )
        number = shipment.shipment_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        user = await session.get(User, user_id)
        return await receive_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        user = await session.get(User, user_id)
        return await receive_page(request, error="Разрешение инцидента заблокировано ограничениями целостности. Проверьте состав.", user=user, session=session)
    message = f"Инцидент по отправлению № {number} разрешён, отправление принято полностью."
    return RedirectResponse(url=f"/receive?message={quote(message, safe='')}", status_code=303)


async def _grouped_enabled(session: AsyncSession) -> bool:
    return bool(await session.scalar(text(
        "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
    )))


@router.get("/requests/grouped")
async def grouped_requests_page(
    request: Request, query: str = "", selected_request: uuid.UUID | None = None, error: str | None = None,
    message: str | None = None, period_from: OptionalFilterDate = None,
    period_to: OptionalFilterDate = None, mode: str = "active", work: bool = False, user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    parents = (await session.execute(text("""
        SELECT r.id,r.request_number,r.status,r.created_at,r.requested_by,u.full_name AS requester,
               s.id AS shipment_id,s.shipment_number,s.status AS shipment_status,s.created_at AS shipment_created_at
        FROM archive_requests r JOIN users u ON u.id=r.requested_by
        LEFT JOIN shipments s ON s.request_id=r.id
        WHERE (r.requested_by=:actor OR r.status IN (\'submitted\',\'processing\',\'completed\',\'cancelled\'))
          AND (CAST(:selected_id AS uuid) IS NULL OR r.id=:selected_id)
        ORDER BY r.created_at DESC,r.id
    """), {"actor": user.id, "selected_id": selected_request})).mappings().all()
    if selected_request and not parents:
        raise HTTPException(404)
    own_draft = next((p for p in parents if p["status"] == "draft"), None)
    if mode not in ("active", "all", "cancelled"):
        raise HTTPException(422)
    if request.query_params.get("register") == "completed":
        mode = "all"
        parents = [p for p in parents if p["status"] in ("completed", "cancelled")]
    if not selected_request:
        parents = [p for p in parents if (not work or p["status"] in ("submitted", "processing")) and
                   (not period_from or p["created_at"].date() >= period_from)
                   and (not period_to or p["created_at"].date() <= period_to)
                   and (mode == "all" or (p["status"] == "cancelled") == (mode == "cancelled"))]
    requests = []
    for parent in parents:
        items = (await session.execute(text("""
            SELECT i.id,i.card_id,i.status,c.card_number,c.full_name,c.date_of_birth,sc.received_at
            FROM archive_request_items i JOIN cards c ON c.id=i.card_id
            LEFT JOIN shipment_cards sc ON sc.request_item_id=i.id
            WHERE i.request_id=:id AND i.status<>'removed_by_central_office'
            ORDER BY c.full_name,c.card_number
        """), {"id": parent["id"]})).mappings().all()
        history = []
        if selected_request:
            history = (await session.execute(text("""
                SELECT e.occurred_at,u.full_name AS actor,e.event_type,
                       (SELECT c.card_number FROM cards c WHERE c.id::text=e.payload->>'card_id') AS card_number
                FROM domain_events e LEFT JOIN users u ON u.id=e.actor_user_id
                WHERE (e.aggregate_type='archive_request' AND e.aggregate_id=:id)
                   OR (e.aggregate_type='shipment' AND e.aggregate_id=:shipment)
                ORDER BY e.occurred_at DESC,e.id DESC
            """), {"id": parent["id"], "shipment": parent["shipment_id"]})).mappings().all()
        requests.append({"parent": parent, "items": items, "history": history})
    cards = []
    query = query.strip()
    if len(query) >= 2 and selected_request and parents[0]["status"] == "draft":
        cards = (await session.execute(text("""
            SELECT c.id,c.card_number,c.full_name,c.date_of_birth,
                   latest.status AS previous_status, latest.resolution_reason_code AS previous_refusal,
                   EXISTS (SELECT 1 FROM box_card_memberships m JOIN box_cycles bc ON bc.id=m.box_cycle_id
                           JOIN box_placements bp ON bp.box_id=bc.box_id
                           WHERE m.card_id=c.id AND m.removed_at IS NULL AND bc.ended_at IS NULL
                           AND bp.removed_at IS NULL) AS placed
            FROM cards c JOIN locations l ON l.id=c.current_location_id
            LEFT JOIN LATERAL (
                SELECT r.status,r.resolution_reason_code FROM card_writeoff_requests r
                WHERE r.card_id=c.id ORDER BY r.requested_at DESC,r.id DESC LIMIT 1
            ) latest ON true
            WHERE l.kind='archive' AND l.is_active AND c.status='active'
            AND c.custody_status='available' AND c.current_shipment_id IS NULL
            AND strpos(replace(lower(c.full_name),\'ё\',\'е\'),replace(lower(:query),\'ё\',\'е\'))>0
            AND NOT EXISTS (SELECT 1 FROM archive_request_items i
                WHERE i.card_id=c.id AND i.reservation_active)
            AND NOT EXISTS (SELECT 1 FROM card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN (\'submitted\',\'processing\'))
            AND NOT EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments s
                ON s.id=sc.shipment_id WHERE sc.card_id=c.id
                AND s.status IN ('draft','in_transit','partially_received'))
            ORDER BY c.full_name,c.card_number
        """), {"query": query})).mappings().all()
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_grouped_central.html",
        context=_central_requests_context(request, user, requests=requests,
            cards=cards, query=query, error=error, success=message,
            selected_request=selected_request, command_key=uuid.uuid4, own_draft=own_draft,
            period_from=period_from, period_to=period_to, mode=mode, work=work),
    )


@router.post("/requests/grouped/{action}")
async def grouped_central_action(
    request: Request, action: str,
    request_id: uuid.UUID | None = Form(None),
    command_id: uuid.UUID | None = Form(None),
    card_ids: list[uuid.UUID] = Form(default=[]),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    workflow = PostgreSQLGroupedRequests(session)
    try:
        if action == "create":
            if not card_ids:
                await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:actor AS text), 0))"), {"actor": str(user.id)})
                request_id = await session.scalar(text("""
                    SELECT id FROM archive_requests WHERE requested_by=:actor AND status='draft'
                    ORDER BY created_at DESC,id LIMIT 1
                """), {"actor": user.id})
            if card_ids or not request_id:
                request_id = await workflow.create_draft(actor_id=user.id, card_ids=card_ids, command_id=command_id)
        elif action == "edit" and request_id:
            await workflow.edit_draft(request_id=request_id, actor_id=user.id, card_ids=card_ids, command_id=command_id)
        elif action == "submit" and request_id:
            await workflow.submit(request_id=request_id, actor_id=user.id, command_id=command_id)
        elif action == "cancel" and request_id:
            await workflow.cancel(request_id=request_id, actor_id=user.id, command_id=command_id)
        else:
            raise HTTPException(404)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse("/requests/grouped?" + (f"selected_request={request_id}&" if request_id else "") + "error=" + quote(
            str(exc) if isinstance(exc, ValueError) else "Операция не выполнена.", safe=""), status_code=303)
    destination = "/requests/grouped?message=" + quote("Изменения сохранены.", safe="")
    if action in ("create", "edit", "submit"):
        destination += f"&selected_request={request_id}"
    return RedirectResponse(destination, status_code=303)


@router.get("/requests/archive/grouped")
async def grouped_archive_page(
    request: Request, selected_request: uuid.UUID | None = None, error: str | None = None, message: str | None = None,
    user: User = Depends(archive_only), session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    parents = (await session.execute(text("""
        SELECT r.id,r.request_number,r.status,r.created_at,u.full_name AS requester,
               s.id AS shipment_id,s.status AS shipment_status,s.issued_by,
               s.shipment_number,s.created_at AS shipment_created_at,cs.courier_name
        FROM archive_requests r JOIN users u ON u.id=r.requested_by
        LEFT JOIN shipments s ON s.request_id=r.id
        LEFT JOIN grouped_fulfillment_courier_snapshot cs ON cs.shipment_id=s.id
        WHERE r.status IN ('submitted','processing','completed','cancelled')
          AND (CAST(:selected_id AS uuid) IS NULL OR r.id=:selected_id)
        ORDER BY r.created_at DESC,r.id
    """), {"selected_id": selected_request})).mappings().all()
    if selected_request and not parents:
        raise HTTPException(404)
    entries = []
    for parent in parents:
        items = (await session.execute(text("""
            SELECT i.id,i.status,c.card_number,c.full_name,b.box_number,b.id AS box_id,
                   sh.section_name,sh.shelf_name
            FROM archive_request_items i JOIN cards c ON c.id=i.card_id
            LEFT JOIN box_card_memberships m ON m.card_id=c.id AND m.removed_at IS NULL
            LEFT JOIN box_card_memberships original ON original.id=i.source_membership_id
            LEFT JOIN box_cycles bc ON bc.id=coalesce(original.box_cycle_id,m.box_cycle_id)
            LEFT JOIN boxes b ON b.id=bc.box_id
            LEFT JOIN LATERAL (
                SELECT p.shelf_id FROM box_placements p WHERE p.box_id=b.id
                AND ((original.id IS NULL AND p.removed_at IS NULL)
                    OR (original.id IS NOT NULL AND p.placed_at<=original.removed_at
                        AND (p.removed_at IS NULL OR p.removed_at>=original.removed_at)))
                ORDER BY p.placed_at DESC LIMIT 1
            ) bp ON true
            LEFT JOIN archive_shelves sh ON sh.id=bp.shelf_id
            WHERE i.request_id=:id AND i.status<>'removed_by_central_office'
            ORDER BY c.full_name,c.card_number
        """), {"id": parent["id"]})).mappings().all()
        history = []
        if selected_request:
            history = (await session.execute(text("""
                SELECT e.occurred_at,u.full_name AS actor,
                    CASE e.event_type
                        WHEN 'archive_request.created' THEN 'Заявка создана'
                        WHEN 'archive_request.item_added' THEN 'Карта добавлена в заявку'
                        WHEN 'archive_request.submitted' THEN 'Заявка направлена в архив'
                        WHEN 'archive_request.item_received' THEN 'Карта получена в ЦО'
                        WHEN 'archive_request.processing_started' THEN 'Начата обработка'
                        WHEN 'archive_request.item_extracted' THEN 'Карта извлечена'
                        WHEN 'archive_request.item_marked_not_found' THEN 'Карта не найдена'
                        WHEN 'archive_request.item_removed_by_archive' THEN 'Карта исключена архивом'
                        WHEN 'archive_request.item_result_corrected' THEN 'Результат исправлен'
                        WHEN 'archive_request.completed' THEN 'Заявка завершена'
                        WHEN 'archive_request.cancelled' THEN 'Заявка отменена'
                        ELSE e.event_type END AS label
                FROM domain_events e LEFT JOIN users u ON u.id=e.actor_user_id
                WHERE e.aggregate_type='archive_request' AND e.aggregate_id=:id
                ORDER BY e.occurred_at DESC,e.id DESC
            """), {"id":parent["id"]})).mappings().all()
        shipment_history = []
        if selected_request and parent["shipment_id"]:
            shipment_history = (await session.execute(text("""
                SELECT e.occurred_at,u.full_name AS actor,
                    CASE e.event_type
                        WHEN 'shipment.created' THEN 'Отправление создано'
                        WHEN 'shipment.draft_created' THEN 'Создан черновик'
                        WHEN 'shipment.handed_over' THEN 'Передано курьеру'
                        WHEN 'shipment.received' THEN 'Получено в ЦО'
                        WHEN 'shipment.cancelled' THEN 'Отправление отменено'
                        WHEN 'shipment.courier_changed' THEN 'Курьер изменён'
                        ELSE e.event_type END AS label
                FROM domain_events e LEFT JOIN users u ON u.id=e.actor_user_id
                WHERE e.aggregate_type='shipment' AND e.aggregate_id=:id
                ORDER BY e.occurred_at DESC,e.id DESC
            """), {"id":parent["shipment_id"]})).mappings().all()
        entries.append({"parent": parent, "items": items, "history": history,
                        "shipment_history": shipment_history})
    couriers = (await session.execute(text("""
        SELECT id,full_name FROM couriers WHERE is_active ORDER BY full_name
    """))).mappings().all()
    boxes = (await session.execute(text("""
        SELECT b.id,b.box_number FROM boxes b JOIN locations l ON l.id=b.current_location_id
        WHERE l.kind='archive' AND l.is_active AND b.status='active'
        AND b.current_shipment_id IS NULL
        AND NOT EXISTS (SELECT 1 FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
            WHERE sb.box_id=b.id AND s.status IN ('draft','in_transit','partially_received'))
        ORDER BY b.box_number
    """))).mappings().all()
    return await _render_page(request, user, session, "postgresql_grouped_archive.html",
        command_key=uuid.uuid4, entries=entries, couriers=couriers, boxes=boxes, actor_id=user.id,
        error=error, success=message, selected_request=selected_request)


@router.post("/requests/archive/grouped/{action}")
async def grouped_archive_action(
    request: Request, action: str,
    request_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    item_id: uuid.UUID | None = Form(None),
    shipment_id: uuid.UUID | None = Form(None),
    box_id: uuid.UUID | None = Form(None),
    courier_id: uuid.UUID | None = Form(None),
    comment: str = Form(""), reason: str = Form(""),
    user: User = Depends(archive_only), session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    workflow = PostgreSQLGroupedRequests(session)
    args = {"request_id": request_id, "actor_id": user.id}
    try:
        if action == "start":
            await workflow.start_processing(**args, command_id=command_id)
        elif action == "not-found" and item_id:
            await workflow.mark_not_found(**args, item_id=item_id, comment=comment, command_id=command_id)
        elif action == "remove" and item_id and box_id:
            await workflow.remove_item(**args, item_id=item_id, target_box_id=box_id, comment=comment, command_id=command_id)
        elif action == "restore" and item_id and box_id:
            await workflow.restore_item(**args, item_id=item_id, source_box_id=box_id, command_id=command_id)
        elif action == "complete-empty":
            await workflow.complete_empty(**args, command_id=command_id)
        elif action == "draft" and courier_id:
            await workflow.create_fulfillment_draft(**args, courier_id=courier_id, command_id=command_id)
        elif action == "courier" and shipment_id and courier_id:
            await workflow.change_fulfillment_courier(shipment_id=shipment_id, actor_id=user.id,
                                                      courier_id=courier_id, command_id=command_id)
        elif action == "handover" and shipment_id:
            await workflow.handover(shipment_id=shipment_id, actor_id=user.id, command_id=command_id)
        elif action == "cancel":
            form = await request.form()
            return_boxes = {
                uuid.UUID(key.removeprefix("return_box_")): uuid.UUID(str(value))
                for key, value in form.items() if key.startswith("return_box_") and value
            }
            await workflow.cancel(**args, reason=reason, return_boxes=return_boxes, command_id=command_id)
        else:
            raise HTTPException(400, "Недостаточно данных для операции")
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse(f"/requests/archive/grouped?selected_request={request_id}&error=" + quote(
            str(exc) if isinstance(exc, ValueError) else "Операция не выполнена.", safe=""), status_code=303)
    return RedirectResponse(f"/requests/archive/grouped?selected_request={request_id}&message=" + quote("Изменения сохранены.", safe=""), status_code=303)


writeoff_roles = require_pg_role("central_office", "archive")


@router.get("/writeoff")
async def writeoff_page(
    request: Request, query: str = "", error: str | None = None,
    message: str | None = None, user: User = Depends(writeoff_roles),
    session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    rows = (await session.execute(text("""
        SELECT r.*, c.card_number, c.full_name,
               COALESCE(e.payload->>'actor_name', u.full_name) AS initiator,
               result.payload->>'actor_name' AS resolver
        FROM card_writeoff_requests r JOIN cards c ON c.id=r.card_id
        JOIN users u ON u.id=r.requested_by
        LEFT JOIN LATERAL (
            SELECT payload FROM domain_events WHERE aggregate_type='card_writeoff_request'
            AND aggregate_id=r.id AND event_type='card_writeoff_request.submitted'
            ORDER BY id LIMIT 1
        ) e ON true
        LEFT JOIN LATERAL (
            SELECT payload FROM domain_events WHERE aggregate_type='card_writeoff_request'
            AND aggregate_id=r.id AND event_type IN ('card_writeoff_request.completed',
                'card_writeoff_request.rejected','card_writeoff_request.cancelled')
            ORDER BY id DESC LIMIT 1
        ) result ON true
        ORDER BY CASE WHEN r.status IN ('submitted','processing') THEN 0 ELSE 1 END,
                 r.requested_at DESC,r.id
    """))).mappings().all()
    cards = []
    query = query.strip()
    if user.role == "central_office" and query:
        cards = (await session.execute(text("""
            SELECT c.id,c.card_number,c.full_name,c.date_of_birth
            FROM cards c JOIN locations l ON l.id=c.current_location_id
            WHERE l.kind IN ('central_office','archive') AND l.is_active
            AND c.status='active' AND c.custody_status='available'
            AND c.current_shipment_id IS NULL AND c.full_name ILIKE :query
            AND NOT EXISTS (SELECT 1 FROM card_writeoff_requests r
                WHERE r.card_id=c.id AND r.status IN ('submitted','processing'))
            AND NOT EXISTS (SELECT 1 FROM archive_request_items i
                WHERE i.card_id=c.id AND i.reservation_active)
            AND NOT EXISTS (SELECT 1 FROM box_card_memberships m
                WHERE m.card_id=c.id AND m.removed_at IS NULL)
            AND NOT EXISTS (SELECT 1 FROM card_placements cp WHERE cp.card_id=c.id AND cp.removed_at IS NULL)
            AND NOT EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments sh
                ON sh.id=sc.shipment_id WHERE sc.card_id=c.id AND sc.received_at IS NULL
                AND sh.status IN ('draft','in_transit','partially_received'))
            ORDER BY c.full_name,c.card_number
        """), {"query": "%" + query + "%"})).mappings().all()
    can_execute = user.role == "archive" and bool(await session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM user_permissions
            WHERE user_id=:actor AND permission_code='card_writeoff_execute')
    """), {"actor": user.id}))
    context = _central_requests_context if user.role == "central_office" else _archive_context
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_writeoff.html",
        context=context(request, user, rows=rows, cards=cards, query=query,
                        is_central=user.role == "central_office",
                        can_execute=can_execute, error=error, success=message),
    )


@router.post("/writeoff/{action}")
async def writeoff_action(
    action: str, request_id: uuid.UUID | None = Form(None),
    card_id: uuid.UUID | None = Form(None), reason_code: str = Form(""),
    reason: str = Form(""), comment: str = Form(""),
    rejection_resolved: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(writeoff_roles),
    session: AsyncSession = Depends(get_pg_session),
):
    from medarchive.services.postgresql_card_writeoff import PostgreSQLCardWriteoffRequests

    if not await _grouped_enabled(session):
        raise HTTPException(404)
    workflow = PostgreSQLCardWriteoffRequests(session)
    try:
        if action == "submit" and card_id and user.role == "central_office":
            await workflow.submit(actor_id=user.id, card_id=card_id,
                                  reason_code=reason_code, comment=comment,
                                  rejection_resolved=rejection_resolved, command_id=command_id)
        elif action == "cancel" and request_id:
            await workflow.cancel(request_id=request_id, actor_id=user.id,
                                  role=user.role, reason=reason, command_id=command_id)
        elif action == "start" and request_id and user.role == "archive":
            await workflow.start_processing(request_id=request_id, actor_id=user.id, command_id=command_id)
        elif action == "reject" and request_id and user.role == "archive":
            await workflow.reject(request_id=request_id, actor_id=user.id,
                                  reason_code=reason_code, comment=comment, command_id=command_id)
        elif action == "execute" and request_id and user.role == "archive":
            await workflow.execute(request_id=request_id, actor_id=user.id, command_id=command_id)
        else:
            raise HTTPException(403)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse("/writeoff?error=" + quote(
            str(exc) if isinstance(exc, ValueError) else "Операция не выполнена.", safe=""),
            status_code=303)
    return RedirectResponse("/writeoff?message=" + quote("Изменения сохранены.", safe=""),
                            status_code=303)
