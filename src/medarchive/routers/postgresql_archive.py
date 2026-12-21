"""PostgreSQL archive receiving, storage and request fulfilment pages."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import func, literal_column, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.presentation import ZONE
from medarchive.feedback import reject_field, wants_html
from medarchive.adapters.postgresql.models import (
    ArchiveShelf,
    Branch,
    Box,
    BoxCardMembership,
    BoxPlacement,
    Card,
    CardPlacement,
    Courier,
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
from medarchive.services.service_year import reject_year_override
from medarchive.services.postgresql_manifest import manifest_cards


router = APIRouter()
archive_only = require_pg_role("archive")
central_only = require_pg_role("central_office")
receiver = require_pg_role("archive", "branch", "central_office")
requester = require_pg_role("branch", "central_office")


async def _unit(session, user):
    return await session.scalar(select(Location).where(
        Location.kind == user.role, Location.branch_id == user.branch_id, Location.is_active.is_(True)
    ))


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
            {"url": "/requests", "label": "Заявки"},
        ],
    }
    if user.role in ("branch", "central_office"):
        label = "Филиал" if user.role == "branch" else "Центральный офис"
        context.update(role_label=label, user_branch=label, user_role_pill=label)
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
    user: User = Depends(receiver),
    session: AsyncSession = Depends(get_pg_session),
):
    archive = await _unit(session, user)
    mode = request.query_params.get("mode", "active")
    if mode not in ("active", "done", "all"):
        mode = "active"
    today = datetime.now(ZONE).date()
    created_from = request.query_params.get("created_from", (today - timedelta(days=6)).isoformat())
    created_to = request.query_params.get("created_to", today.isoformat())
    incoming = []
    if archive is not None:
        shipment_scope = Shipment.status.in_(("in_transit", "partially_received"))
        if not selected_shipment and mode != "active":
            shipment_scope = Shipment.status.in_(("received",) if mode == "done" else ("in_transit", "partially_received", "received"))
            for raw, lower in ((created_from, True), (created_to, False)):
                if raw:
                    try:
                        boundary = datetime.combine(date.fromisoformat(raw), time.min if lower else time.max, ZONE)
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
        from medarchive.routers.postgresql_shipments import _courier_names_at_assignment, _department_name
        names = await _courier_names_at_assignment(session, [row[0].id for row in rows])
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
            origins = dict((await session.execute(select(Branch.id, Branch.name).where(
                Branch.id.in_({card.origin_branch_id for _, card in manifest_rows})
            ))).all())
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
                    {"card_number": card.card_number, "full_name": card.full_name,
                     "year": card.service_year, "origin": origins.get(card.origin_branch_id)}
                    for box_id, card in manifest_rows if box_id == box.id
                ]
                manifest_boxes.append({
                    "id": box.id,
                    "received": received_at is not None and box.current_shipment_id != shipment.id,
                    "box_number": box.box_number,
                    "cards": members,
                })
            standalone_cards = [
                {"card_number": card.card_number, "full_name": card.full_name,
                     "year": card.service_year, "origin": origins.get(card.origin_branch_id)}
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
            incoming.append({
                "discrepancies": discrepancies,
                "id": shipment.id,
                "number": shipment.shipment_number,
                "source": await _department_name(session, source),
                "courier": names.get(shipment.id, courier.full_name),
                "destination": await _department_name(session, archive),
                "role": user.role,
                "handed_over_at": shipment.handed_over_at,
                "created_at": shipment.created_at,
                "received_at": shipment.received_at,
                "box_count": box_count,
                "card_count": card_count,
                "boxes": manifest_boxes,
                "standalone_cards": standalone_cards,
                "boxed": shipment.boxed,
            })
    if selected_shipment and not incoming:
        raise HTTPException(404)
    if selected_shipment:
        return await _render_page(
            request, user, session, "postgresql_receive_detail.html",
            shipment=incoming[0], error=error, success=message, command_key=uuid.uuid4,
        )
    return await _render_page(
        request, user, session, "postgresql_receive.html",
        incoming=incoming, mode=mode, created_from=created_from, created_to=created_to,
        error=error, success=message, command_key=uuid.uuid4,
    )


@router.post("/receive/discrepancy/resolve")
async def resolve_discrepancy(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    discrepancy_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(receiver),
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
    user: User = Depends(receiver),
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


@router.post("/receive/issue")
async def receive_issue(
    request: Request,
    shipment_id: uuid.UUID = Form(...),
    actual_count: int = Form(..., ge=0, le=2147483647),
    composition_mismatch: bool = Form(...),
    command_id: uuid.UUID = Form(...),
    user: User = Depends(requester),
    session: AsyncSession = Depends(get_pg_session),
):
    form = await request.form()
    fields = {"shipment_id", "actual_count", "composition_mismatch", "command_id"}
    if any(len(form.getlist(key)) != 1 for key in fields) or "box_id" in form or "card_id" in form:
        raise HTTPException(422, "Для сверки укажите один результат для всего отправления")
    path = "/central/receive/grouped" if user.role == "central_office" else "/branch/receive"
    url = f"{path}?selected_shipment={shipment_id}"
    try:
        result = await PostgreSQLShipmentWorkflow(session).receive_issue(
            shipment_id=shipment_id, actor_id=user.id, command_id=command_id,
            actual_count=actual_count, composition_mismatch=composition_mismatch,
        )
        # A mismatch is also a committed, replayable attempt.
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        reason = str(exc) if isinstance(exc, ValueError) else "Приёмка заблокирована ограничениями целостности."
        return RedirectResponse(f"{url}&error={quote(reason)}", 303)
    if not result["accepted"]:
        reason = f"По реестру {result['expected']}, фактически {result['actual']}."
        if result["composition_mismatch"]:
            reason += " Фактический состав расходится с реестром."
        reason += " Отправление не принято. Устраните расхождение и повторите сверку."
        return RedirectResponse(f"{url}&error={quote(reason)}", 303)
    return RedirectResponse(url + "&message=" + quote("Отправление принято полностью."), 303)


@router.post("/receive/box")
async def receive_box(
    request: Request,
    actual_count: int = Form(..., ge=0, le=2147483647),
    composition_mismatch: bool = Form(False),
    shipment_id: uuid.UUID = Form(...),
    box_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(receiver),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        result = await PostgreSQLShipmentWorkflow(session).receive_box(
            shipment_id=shipment_id, box_id=box_id, actor_id=user.id, command_id=command_id,
            actual_count=actual_count, composition_mismatch=composition_mismatch,
        )
        await session.commit()
        if not result["accepted"]:
            reason = f"По реестру {result['expected']}, фактически {result['actual']}."
            if result["composition_mismatch"]:
                reason += " Фактический состав расходится с реестром."
            reason += " Коробка не принята. Устраните расхождение и повторите проверку."
            return RedirectResponse(f"/receive?selected_shipment={shipment_id}&error={quote(reason)}", 303)
        message = ("Коробка принята. Карты извлечены и переданы ЦО, коробка списана."
                   if result.get("auto_unpacked") else "Коробка принята.")
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await receive_page(request, selected_shipment=shipment_id, error=str(exc) if isinstance(exc, ValueError)
                                  else "Приёмка заблокирована ограничениями целостности.",
                                  user=user, session=session)
    return RedirectResponse(url=f"/receive?selected_shipment={shipment_id}&message={quote(message, safe='')}", status_code=303)


def _placement_tab(request: Request) -> str:
    if request.url.path in ("/placement/move-box", "/placement/remove-box", "/placement/correct-box"):
        return "move"
    tab = request.query_params.get("tab")
    return tab if tab in ("move", "pack") else "place"


def _placement_success(request: Request, message: str):
    return RedirectResponse("/placement?" + urlencode({"tab": _placement_tab(request), "message": message}), 303)


async def _box_summary(session, ids):
    """Only aggregate authorized boxes. A membership counts once regardless of request history."""
    rows = (await session.execute(text("""
        SELECT m.box_id, count(*) AS amount,
               bool_or(EXISTS (SELECT FROM archive_request_items i
                   WHERE i.card_id=m.card_id AND i.reservation_active)) AS reserved,
               bool_or(EXISTS (SELECT FROM archive_request_items i
                   WHERE i.card_id=m.card_id AND i.reservation_active AND i.status='not_found')) AS missing
        FROM box_card_memberships m
        WHERE m.removed_at IS NULL AND m.box_id=ANY(CAST(:ids AS uuid[]))
        GROUP BY m.box_id
    """), {"ids": ids})).mappings()
    return {row.box_id: row for row in rows}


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
    target_storage = await _grouped_enabled(session)
    form = await request.form() if request.method == "POST" else None
    tab = _placement_tab(request)
    if form and form.get("operation") == "move":
        tab = "move"
    boxes, cards, shelves = [], [], []
    card_count = pending_count = 0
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
        pending = select(Box).where(
            Box.current_location_id == archive.id,
            Box.status == "active",
            ~active_box_placement,
            ~active_manifest_box,
        )
        if target_storage and tab != "place" and not selected_box:
            pending_count = await session.scalar(pending.with_only_columns(func.count(Box.id)))
        else:
            boxes = list(await session.scalars(pending.order_by(Box.box_number)))
            pending_count = len(boxes)

        active_card_placement = select(CardPlacement.id).where(
            CardPlacement.card_id == Card.id, CardPlacement.removed_at.is_(None)
        ).exists()
        active_membership = (
            select(BoxCardMembership.id)
            .where(
                BoxCardMembership.card_id == Card.id,
                BoxCardMembership.removed_at.is_(None),
            )
            .exists()
        )
        loose = select(Card).where(
            Card.current_location_id == archive.id,
            Card.status == "active",
            ~active_card_placement,
            ~active_membership,
            ~active_manifest_card,
        )
        if not target_storage:
            cards = list(await session.scalars(loose.order_by(Card.card_number)))
        elif tab == "pack" and not selected_box:
            # Keep the original visible set. Only offer cards eligible for the packing command.
            cards = (await session.execute(loose.with_only_columns(
                Card.id, Card.card_number, Card.full_name, Card.service_year, Card.origin_branch_name,
                literal_column("""cards.custody_status='available' AND cards.current_shipment_id IS NULL
                    AND NOT EXISTS (SELECT FROM archive_request_items i
                        WHERE i.card_id=cards.id AND i.reservation_active)
                    AND NOT EXISTS (SELECT FROM card_writeoff_requests w
                        WHERE w.card_id=cards.id AND w.status IN ('submitted','processing'))
                    AND NOT EXISTS (SELECT FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                        WHERE sc.card_id=cards.id AND sc.received_at IS NULL
                        AND s.status IN ('draft','in_transit','partially_received'))""").label("eligible")
            ).order_by(Card.card_number, Card.service_year, Card.id))).mappings().all()
            card_count = len(cards)
        else:
            card_count = await session.scalar(loose.with_only_columns(func.count(Card.id)))
        shelves = list((
            await session.scalars(
                select(ArchiveShelf).where(ArchiveShelf.is_active.is_(True))
                .order_by(ArchiveShelf.section_name, ArchiveShelf.shelf_name)
            )
        ).all())

    placed_boxes = []
    placed_cards = []
    if archive is not None and (not target_storage or tab == "move" or selected_box):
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
    if archive is not None and not target_storage:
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
    storage_boxes = boxes + [row[0] for row in placed_boxes]
    focused_box = None
    if selected_box:
        focused_box = next((box for box in storage_boxes if box.id == selected_box), None)
        if focused_box is None:
            raise HTTPException(404)
        boxes = [box for box in boxes if box.id == selected_box]
        placed_boxes = [row for row in placed_boxes if row[0].id == selected_box]
        tab = "place" if boxes else "move"

    if not target_storage:
        # Historical databases still support individual shelf placement and inline packing.
        members = {box.id: [] for box in storage_boxes}
        for box_id, card in await session.execute(
            select(BoxCardMembership.box_id, Card).join(Card, Card.id == BoxCardMembership.card_id)
            .where(BoxCardMembership.box_id.in_(members.keys()), BoxCardMembership.removed_at.is_(None))
            .order_by(Card.card_number)
        ):
            members[box_id].append(card)
        items = [{"box": box, "cards": members[box.id]} for box in storage_boxes
                 if not focused_box or box == focused_box]
        return await _render_page(
            request, user, session, "postgresql_placement_legacy.html", target_storage=False,
            storage_boxes=storage_boxes, storage_items=items, focused_box=focused_box,
            box_items=[item for item in items if item["box"] in boxes],
            boxes=boxes, cards=cards, shelves=shelves, placed_boxes=placed_boxes, placed_cards=placed_cards,
            empty_box_ids={key for key, value in members.items() if not value},
            reserved_card_ids=set(), reserved_box_ids=set(), missing_boxes=set(), can_correct_placement=False,
            error=error, success=message,
        )

    rows = [(box, None) for box in boxes] + [(box, shelf) for box, _, shelf in placed_boxes]
    summary = await _box_summary(session, [box.id for box, _ in rows]) if rows else {}
    can_correct = tab == "move" and bool(await session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM public.user_permissions
            WHERE user_id=:actor AND permission_code='placement_correct')
    """), {"actor": user.id}))
    has_destination = bool(shelves) and (tab != "move" or len(shelves) > 1)
    can_assign = has_destination and any(not summary.get(box.id, {}).get("reserved") for box, _ in rows)
    feedback = getattr(request.state, "feedback", {})
    retry = form if form and request.url.path in ("/placement/box", "/placement/move-box") else {}
    if retry and not any(str(box.id) == retry.get("box_id") and has_destination
                         and not summary.get(box.id, {}).get("reserved") for box, _ in rows):
        retry = {}
    if feedback and (not can_correct or not summary.get(selected_box, {}).get("reserved")):
        error = feedback["message"]
    return await _render_page(
        request, user, session, "postgresql_placement.html",
        pending_count=pending_count, card_count=card_count, rows=rows, cards=cards, shelves=shelves,
        summary=summary, can_correct=can_correct, focused_box=focused_box, tab=tab,
        selected=set(form.getlist("card_ids" if tab == "pack" else "box_ids")) if form else set(),
        submitted=form or {}, retry=retry, retry_error=error if retry else None,
        can_assign=can_assign, error=None if retry else error, success=message,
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
    return_storage: bool = Form(False),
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
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(str(exc), safe=""), 303)
        return await placement_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote("Не удалось изменить состав коробки.", safe=""), 303)
        return await placement_page(
            request, error="Не удалось изменить состав коробки.",
            user=user, session=session,
        )
    if return_storage:
        return RedirectResponse(f"/storage?box_id={box_id}&message=Карта+добавлена+во+внутреннюю+коробку", 303)
    return RedirectResponse("/placement?message=Карта+добавлена+во+внутреннюю+коробку", status_code=303)


@router.post("/placement/remove-card-from-box")
async def archive_remove_card_from_internal_box(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    return_storage: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(archive_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).remove_card_from_box(
            box_id=box_id, card_id=card_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        message = str(exc) if isinstance(exc, ValueError) else "Сначала снимите коробку с архивной полки."
        if return_storage:
            return RedirectResponse(f"/storage?box_id={box_id}&error=" + quote(message, safe=""), 303)
        return await placement_page(request, error=message, user=user, session=session)
    if return_storage:
        return RedirectResponse(f"/storage?box_id={box_id}&message=Карта+извлечена+из+коробки", 303)
    return _placement_success(request, "Карта извлечена из внутренней коробки")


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
        await reject_year_override(request)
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
    return _placement_success(request, message)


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
    return _placement_success(request, "Коробка размещена")


@router.post("/placement/correct-box")
async def correct_box_placement(
    request: Request,
    box_id: uuid.UUID = Form(...),
    shelf_id: uuid.UUID = Form(...),
    reason_code: str = Form(...),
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
        message = str(exc) if isinstance(exc, ValueError) else "Исправление заблокировано."
        if wants_html(request):
            reject_field(request, "shelf_id", message, box_id=box_id, shelf_id=shelf_id, reason_code=reason_code)
            selected = box_id if (await request.form()).get("focused") else None
            return await placement_page(request, selected_box=selected, user=user, session=session)
        return await placement_page(request, error=message, user=user, session=session)
    return _placement_success(request, "Размещение исправлено.")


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
    return _placement_success(request, "Коробка перемещена.")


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
    return _placement_success(request, "Коробки обработаны.")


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
    return _placement_success(request, "Коробка снята с полки")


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
    if return_storage and request.query_params.get("tab") not in ("place", "move"):
        return RedirectResponse("/storage?placement=unplaced", status_code=303)
    message = f"Пустая коробка {number} списана."
    return _placement_success(request, message)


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
async def archive_requests_page(user: User = Depends(archive_only)):
    return RedirectResponse("/requests/archive/grouped", status_code=303)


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
    if user.role in ("branch", "central_office"):
        label = "Филиал" if user.role == "branch" else "Центральный офис"
        context.update(role_label=label, user_branch=label, user_role_pill=label)
    context.update(extra)
    return context


@router.get("/requests/new")
async def central_archive_request_page(query: str = "", user: User = Depends(central_only)):
    suffix = "?query=" + quote(query, safe="") if query else ""
    return RedirectResponse("/requests/grouped" + suffix, status_code=303)


async def _grouped_enabled(session: AsyncSession) -> bool:
    return bool(await session.scalar(text(
        "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
    )))


def _request_list_params(period_from=None, period_to=None, mode="active", work=False, register=""):
    """Only non-sensitive, recognized list filters may survive a detail transition."""
    params = {}
    if period_from:
        params["period_from"] = period_from.isoformat()
    if period_to:
        params["period_to"] = period_to.isoformat()
    if mode in ("all", "cancelled"):
        params["mode"] = mode
    if work:
        params["work"] = "true"
    if register == "completed":
        params["register"] = register
    return params


@router.post("/requests/grouped")
@router.get("/requests/grouped")
async def grouped_requests_page(
    request: Request, query: str = "", selected_request: uuid.UUID | None = None, error: str | None = None,
    message: str | None = None, period_from: OptionalFilterDate = None,
    period_to: OptionalFilterDate = None, mode: str = "active", work: bool = False, user: User = Depends(requester),
    session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    unit = await _unit(session, user)
    if unit is None:
        raise HTTPException(403)
    parents = (await session.execute(text("""
        SELECT r.id,r.request_number,r.status,r.created_at,r.requested_by,u.full_name AS requester,
               s.id AS shipment_id,s.shipment_number,s.status AS shipment_status,s.created_at AS shipment_created_at
        FROM archive_requests r JOIN users u ON u.id=r.requested_by
        LEFT JOIN shipments s ON s.request_id=r.id AND s.status<>'cancelled'
        WHERE (r.requested_by=:actor OR r.status IN (\'submitted\',\'processing\',\'completed\',\'cancelled\'))
          AND (r.requester_location_id=:unit OR (r.requester_location_id IS NULL AND :role='central_office'))
          AND (CAST(:selected_id AS uuid) IS NULL OR r.id=:selected_id)
        ORDER BY r.created_at DESC,r.id
    """), {"unit": unit.id, "role": user.role, "actor": user.id, "selected_id": selected_request})).mappings().all()
    if selected_request and not parents:
        raise HTTPException(404)
    own_draft = next((p for p in parents if p["status"] == "draft"), None)
    if mode not in ("active", "all", "cancelled"):
        raise HTTPException(422)
    if request.query_params.get("register") == "completed":
        mode = "all"
        if not selected_request:
            parents = [p for p in parents if p["status"] in ("completed", "cancelled")]
    if not selected_request:
        parents = [p for p in parents if (not work or p["status"] in ("submitted", "processing")) and
                   (not period_from or p["created_at"].astimezone(ZONE).date() >= period_from)
                   and (not period_to or p["created_at"].astimezone(ZONE).date() <= period_to)
                   and (mode == "all" or (p["status"] == "cancelled") == (mode == "cancelled"))]
    requests = []
    for parent in parents:
        items = (await session.execute(text("""
            SELECT i.id,i.card_id,i.status,c.card_number,c.full_name,c.date_of_birth,c.service_year,
                   (SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin,
                   CASE WHEN i.status='completed' THEN i.resolved_at END AS received_at
            FROM archive_request_items i JOIN cards c ON c.id=i.card_id
            WHERE i.request_id=:id AND i.status<>'removed_by_central_office'
            ORDER BY c.full_name,c.card_number
        """), {"id": parent["id"]})).mappings().all()
        requests.append({"parent": parent, "items": items})
    cards = []
    query = query.strip()
    if request.method == "POST":
        query = str((await request.form()).get("query", "")).strip()
    if len(query) >= 2 and selected_request and parents[0]["status"] == "draft":
        cards = (await session.execute(text("""
            SELECT c.id,c.card_number,c.full_name,c.date_of_birth,
                   c.service_year,(SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin,
                   latest.status AS previous_status, latest.resolution_reason_code AS previous_refusal,
                   EXISTS (SELECT 1 FROM box_card_memberships m
                           JOIN box_placements bp ON bp.box_id=m.box_id
                           WHERE m.card_id=c.id AND m.removed_at IS NULL
                           AND bp.removed_at IS NULL) AS placed
            FROM cards c JOIN locations l ON l.id=c.current_location_id
            LEFT JOIN LATERAL (
                SELECT r.status,r.resolution_reason_code FROM card_writeoff_requests r
                WHERE r.card_id=c.id ORDER BY r.requested_at DESC,r.id DESC LIMIT 1
            ) latest ON true
            WHERE l.kind='archive' AND l.is_active AND c.status='active'
            AND (:role='central_office' OR c.origin_branch_id=:branch)
            AND c.custody_status='available' AND c.current_shipment_id IS NULL
            AND strpos(replace(lower(c.full_name),\'ё\',\'е\'),replace(lower(:query),\'ё\',\'е\'))>0
            AND NOT EXISTS (SELECT 1 FROM archive_request_items i
                WHERE i.card_id=c.id AND (i.reservation_active OR
                    (i.request_id=:selected_id AND i.status<>'removed_by_central_office')))
            AND NOT EXISTS (SELECT 1 FROM card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN (\'submitted\',\'processing\'))
            AND NOT EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments s
                ON s.id=sc.shipment_id WHERE sc.card_id=c.id
                AND s.status IN ('draft','in_transit','partially_received'))
            ORDER BY c.full_name,c.card_number
        """), {"query": query, "role": user.role, "branch": user.branch_id,
               "selected_id": selected_request})).mappings().all()
    list_params = _request_list_params(period_from, period_to, mode, work, request.query_params.get("register", ""))
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_grouped_central.html",
        context=_central_requests_context(request, user, requests=requests,
            cards=cards, query=query, error=error, success=message,
            selected_request=selected_request, command_key=uuid.uuid4, own_draft=own_draft,
            period_from=period_from, period_to=period_to, mode=mode, work=work,
            list_params=list_params, list_query=urlencode(list_params)),
    )


@router.post("/requests/grouped/{action}")
async def grouped_central_action(
    request: Request, action: str,
    request_id: uuid.UUID | None = Form(None),
    command_id: uuid.UUID | None = Form(None),
    card_ids: list[uuid.UUID] = Form(default=[]),
    list_period_from: str = Form(""), list_period_to: str = Form(""),
    list_mode: str = Form("active"), list_work: bool = Form(False), list_register: str = Form(""),
    user: User = Depends(requester),
    session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    workflow = PostgreSQLGroupedRequests(session)
    try:
        list_params = _request_list_params(
            date.fromisoformat(list_period_from) if list_period_from else None,
            date.fromisoformat(list_period_to) if list_period_to else None,
            list_mode, list_work, list_register,
        )
    except ValueError:
        raise HTTPException(422, "Некорректный период списка")
    list_suffix = "&" + urlencode(list_params) if list_params else ""
    try:
        if action == "create":
            unit = await _unit(session, user)
            if unit is None:
                raise HTTPException(403)
            if not card_ids:
                await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:actor AS text), 0))"), {"actor": str(user.id)})
                request_id = await session.scalar(text("""
                    SELECT id FROM archive_requests WHERE requested_by=:actor AND status='draft' AND requester_location_id=:unit
                    ORDER BY created_at DESC,id LIMIT 1
                """), {"actor": user.id, "unit": unit.id})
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
            str(exc) if isinstance(exc, ValueError) else "Операция не выполнена.", safe="") + list_suffix, status_code=303)
    destination = "/requests/grouped?message=" + quote("Изменения сохранены.", safe="") + list_suffix
    if action in ("create", "edit", "submit"):
        destination += f"&selected_request={request_id}"
    return RedirectResponse(destination, status_code=303)


@router.get("/requests/archive/grouped")
async def grouped_archive_page(
    request: Request, selected_request: uuid.UUID | None = None, error: str | None = None, message: str | None = None,
    register: str = "active", user: User = Depends(archive_only), session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    if register not in ("active", "new", "completed", "all", "missing"):
        raise HTTPException(422)
    missing = (await session.execute(text("""
        SELECT i.id,i.request_id,r.request_number,r.status,c.card_number,c.full_name,c.service_year,
               b.id AS box_id,b.box_number,sh.section_name,sh.shelf_name,i.resolved_at,
               s.id AS shipment_id
        FROM archive_request_items i
        JOIN archive_requests r ON r.id=i.request_id JOIN cards c ON c.id=i.card_id
        LEFT JOIN shipments s ON s.request_id=r.id AND s.status<>'cancelled'
        LEFT JOIN box_card_memberships m ON m.card_id=c.id AND m.removed_at IS NULL
        LEFT JOIN boxes b ON b.id=m.box_id
        LEFT JOIN box_placements p ON p.box_id=b.id AND p.removed_at IS NULL
        LEFT JOIN archive_shelves sh ON sh.id=p.shelf_id
        WHERE i.status='not_found' AND i.reservation_active
        ORDER BY i.resolved_at,c.card_number,i.id
    """))).mappings().all()
    cancelled = []
    if selected_request:
        cancelled = (await session.execute(text("""
            SELECT id,shipment_number,cancelled_at FROM shipments
            WHERE request_id=:rid AND status='cancelled' ORDER BY cancelled_at DESC
        """), {"rid":selected_request})).mappings().all()
    parents = [] if register == "missing" and not selected_request else (await session.execute(text("""
        SELECT r.id,r.request_number,r.status,r.created_at,u.full_name AS requester,
               coalesce((SELECT name FROM locations WHERE id=r.requester_location_id),'Центральный офис') AS destination,
               s.id AS shipment_id,s.status AS shipment_status,s.issued_by,
               s.shipment_number,s.created_at AS shipment_created_at,s.courier_id,cs.courier_name
        FROM archive_requests r JOIN users u ON u.id=r.requested_by
        LEFT JOIN shipments s ON s.request_id=r.id AND s.status<>'cancelled'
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
            SELECT i.id,i.status,i.reservation_active,c.card_number,c.full_name,c.service_year,c.date_of_birth,
                   (SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin,
                   b.box_number,b.id AS box_id,return_box.box_number AS return_number,
                   sh.section_name,sh.shelf_name
            FROM archive_request_items i JOIN cards c ON c.id=i.card_id
            LEFT JOIN box_card_memberships m ON m.card_id=c.id AND m.removed_at IS NULL
            LEFT JOIN box_card_memberships last_source ON last_source.id=i.source_membership_id
            LEFT JOIN boxes return_box ON return_box.id=last_source.box_id
            LEFT JOIN domain_events extracted ON extracted.aggregate_type='archive_request'
                AND extracted.aggregate_id=i.request_id AND extracted.event_type='archive_request.item_extracted'
                AND extracted.payload->>'item_id'=i.id::text
            LEFT JOIN box_card_memberships original
                ON original.id=CAST(extracted.payload->>'source_membership_id' AS uuid)
            LEFT JOIN box_card_memberships recorded ON recorded.id=i.returned_membership_id
            LEFT JOIN boxes b ON b.id=CASE WHEN i.extracted_at IS NOT NULL THEN original.box_id
                WHEN i.status IN ('not_found','removed_by_archive') THEN recorded.box_id ELSE m.box_id END
            LEFT JOIN LATERAL (
                SELECT p.shelf_id FROM box_placements p WHERE p.box_id=b.id
                AND p.placed_at<=coalesce(original.removed_at,i.resolved_at,clock_timestamp())
                AND (p.removed_at IS NULL OR p.removed_at>=coalesce(original.removed_at,i.resolved_at,clock_timestamp()))
                ORDER BY p.placed_at DESC LIMIT 1
            ) bp ON true
            LEFT JOIN archive_shelves sh ON sh.id=bp.shelf_id
            WHERE i.request_id=:id AND i.status<>'removed_by_central_office'
            ORDER BY c.full_name,c.card_number
        """), {"id": parent["id"]})).mappings().all()
        entries.append({"parent": parent, "items": items})
    couriers = (await session.execute(text("""
        SELECT id,full_name FROM couriers WHERE is_active ORDER BY full_name
    """))).mappings().all()
    boxes = (await session.execute(text("""
        SELECT b.id,b.box_number
        FROM boxes b JOIN locations l ON l.id=b.current_location_id
        WHERE l.kind='archive' AND l.is_active AND b.status='active'
        AND b.current_shipment_id IS NULL
        AND NOT EXISTS (SELECT 1 FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
            WHERE sb.box_id=b.id AND s.status IN ('draft','in_transit','partially_received'))
        ORDER BY b.box_number
    """))).mappings().all()
    return await _render_page(request, user, session, "postgresql_grouped_archive.html",
        missing=missing, cancelled=cancelled, missing_boxes={m["box_id"] for m in missing},
        command_key=uuid.uuid4, entries=entries, couriers=couriers, boxes=boxes, actor_id=user.id,
        error=error, success=message, selected_request=selected_request, register=register)


@router.post("/requests/archive/grouped/{action}")
async def grouped_archive_action(
    request: Request, action: str,
    request_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    item_id: uuid.UUID | None = Form(None),
    shipment_id: uuid.UUID | None = Form(None),
    box_id: uuid.UUID | None = Form(None),
    courier_id: uuid.UUID | None = Form(None),
    comment: str = Form(""), reason: str = Form(""), list_register: str = Form("active"),
    user: User = Depends(archive_only), session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    workflow = PostgreSQLGroupedRequests(session)
    args = {"request_id": request_id, "actor_id": user.id}
    list_suffix = "&register=" + list_register if list_register in ("new", "completed", "all", "missing") else ""
    try:
        if action == "start":
            await workflow.start_processing(**args, command_id=command_id)
        elif action == "found":
            form = await request.form()
            selected = [uuid.UUID(str(value)) for value in form.getlist("item_ids")]
            await workflow.confirm_found(**args, item_ids=selected, command_id=command_id)
        elif action == "locate" and item_id and box_id:
            await workflow.locate(**args, item_id=item_id, box_id=box_id, command_id=command_id)
        elif action == "reopen" and shipment_id:
            await workflow.reopen(**args, shipment_id=shipment_id, command_id=command_id)
        elif action == "not-found" and item_id:
            await workflow.mark_not_found(**args, item_id=item_id, comment=comment, command_id=command_id)
        elif action == "remove" and item_id:
            await workflow.remove_item(**args, item_id=item_id, target_box_id=box_id, comment=comment, command_id=command_id)
        elif action == "restore" and item_id:
            await workflow.restore_item(**args, item_id=item_id, source_box_id=box_id, command_id=command_id)
        elif action == "draft" and courier_id:
            if box_id or item_id or "item_ids" in await request.form() or any(k.startswith("issue_") for k in await request.form()):
                raise ValueError("Состав отправления определяется готовыми картами заявки")
            await workflow.create_fulfillment_draft(**args, courier_id=courier_id, command_id=command_id)
        elif action == "courier" and shipment_id and courier_id:
            await workflow.change_fulfillment_courier(**args, shipment_id=shipment_id,
                                                      courier_id=courier_id, command_id=command_id)
        elif action == "handover" and shipment_id:
            await workflow.handover(**args, shipment_id=shipment_id, command_id=command_id)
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
            str(exc) if isinstance(exc, ValueError) else "Операция не выполнена.", safe="") + list_suffix, status_code=303)
    if action == "locate" and list_register == "missing":
        return RedirectResponse("/requests/archive/grouped?register=missing&message=" +
                                quote("Хранение подтверждено.", safe=""), status_code=303)
    return RedirectResponse(f"/requests/archive/grouped?selected_request={request_id}&message=" + quote("Изменения сохранены.", safe="") + list_suffix, status_code=303)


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
        SELECT r.*, c.card_number, c.full_name,c.service_year,
               (SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin_branch_name,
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
            SELECT c.id,c.card_number,c.full_name,c.date_of_birth,c.service_year,
                   (SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin_branch_name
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
