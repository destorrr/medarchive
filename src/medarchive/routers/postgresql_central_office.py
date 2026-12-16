"""PostgreSQL central-office receiving, packing, dispatch and external custody."""

from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.feedback import reject_field, wants_html
from medarchive.adapters.postgresql.models import (
    Box,
    BoxCardMembership,
    Card,
    Courier,
    Location,
    Shipment,
    ShipmentBox,
    User,
)
from medarchive.routers.date_filters import OptionalFilterDate
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services.postgresql_responsibility import current_responsibilities
from medarchive.services.postgresql_card_custody import PostgreSQLCardCustodyWorkflow
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from medarchive.services.service_year import reject_year_override
from medarchive.routers.postgresql_archive import _grouped_enabled


router = APIRouter()
central_only = require_pg_role("central_office")


async def _central_location(session: AsyncSession) -> Location | None:
    return await session.scalar(
        select(Location).where(
            Location.kind == "central_office", Location.is_active.is_(True)
        )
    )


def _context(request: Request, user: User, **extra) -> dict:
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


async def _render(
    request: Request, user: User, session: AsyncSession, template: str, **extra
):
    return request.app.state.templates.TemplateResponse(
        request=request, name=template, context=_context(request, user, **extra)
    )


@router.get("/central/packing")
async def central_packing_page(
    request: Request,
    box_id: uuid.UUID | None = None,
    message: str | None = None,
    error: str | None = None,
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    location = await _central_location(session)
    boxes, cards, box_items, couriers = [], [], [], []
    destination = None
    if location is not None:
        outgoing = select(Shipment.id).where(Shipment.from_location_id == location.id)
        destination = await session.scalar(select(Location).where(Location.kind == "archive", Location.is_active.is_(True)))
        couriers = list((await session.scalars(select(Courier).where(Courier.is_active.is_(True)).order_by(Courier.full_name))).all())
        active_manifest_box = (
            select(ShipmentBox.box_id)
            .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
            .where(
                ShipmentBox.box_id == Box.id,
                Shipment.status.in_(("draft", "in_transit")),
            )
            .exists()
        )
        boxes = list((
            await session.scalars(
                select(Box).where(
                    or_(Box.current_location_id == location.id, Box.current_shipment_id.in_(outgoing)),
                    Box.status == "active",
                    *([Box.id == box_id] if box_id else []),
                ).order_by(Box.created_at.desc())
            )
        ).all())
        active_membership = (
            select(BoxCardMembership.id)
            .where(
                BoxCardMembership.card_id == Card.id,
                BoxCardMembership.removed_at.is_(None),
            )
            .exists()
        )
        cards = list((
            await session.scalars(
                select(Card).where(
                    Card.current_location_id == location.id,
                    Card.current_shipment_id.is_(None),
                    Card.status == "active",
                    Card.custody_status == "available",
                    ~active_membership,
                ).order_by(Card.card_number)
            )
        ).all())
        for box in boxes:
            box_cards = list((
                await session.scalars(
                    select(Card)
                    .join(BoxCardMembership, BoxCardMembership.card_id == Card.id)
                    .where(
                        BoxCardMembership.box_id == box.id,
                        BoxCardMembership.removed_at.is_(None),
                    ).order_by(Card.card_number)
                )
            ).all())
            locked = await session.scalar(select(active_manifest_box).select_from(Box).where(Box.id == box.id))
            state = "transit" if box.current_shipment_id else "draft" if locked else "free"
            box_items.append({"box": box, "cards": box_cards, "state": state})
    if box_id and not box_items:
        raise HTTPException(404)
    return await _render(
        request, user, session, "postgresql_central_packing.html",
        boxes=boxes, cards=cards, box_items=box_items, selected_box=box_id, couriers=couriers, destination=destination, error=error, success=message, command_key=uuid.uuid4,
    )


@router.post("/central/packing/new-box")
async def central_create_box(
    request: Request,
    card_ids: list[uuid.UUID] = Form(default=[]),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        location = await _central_location(session)
        if location is None:
            raise ValueError("Локация центрального офиса не настроена")
        await reject_year_override(request)
        box = await PostgreSQLShipmentWorkflow(session).create_box(
            location_id=location.id, actor_id=user.id, card_ids=card_ids, command_id=command_id
        )
        number = box.box_number
        new_box_id = box.id
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await central_packing_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await central_packing_page(
            request, error="Не удалось создать коробку. Проверьте выбранные карты.",
            user=user, session=session,
        )
    message = f"Коробка {number} создана."
    return RedirectResponse(
        url=f"/central/packing?box_id={new_box_id}&message={quote(message, safe='')}", status_code=303
    )


@router.post("/central/packing/add-card")
async def central_add_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(central_only),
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
        return await central_packing_page(request, box_id=box_id, error=str(exc), user=user, session=session)
    return RedirectResponse(f"/central/packing?box_id={box_id}&message=Карта+добавлена+в+коробку", status_code=303)


@router.post("/central/packing/remove-card")
async def central_remove_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(central_only),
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
        return await central_packing_page(request, box_id=box_id, error=str(exc), user=user, session=session)
    return RedirectResponse(f"/central/packing?box_id={box_id}&message=Карта+извлечена+из+коробки", status_code=303)


@router.post("/central/packing/write-off-box")
async def central_write_off_box(
    request: Request, box_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(central_only), session: AsyncSession = Depends(get_pg_session),
):
    try:
        box = await PostgreSQLShipmentWorkflow(session).write_off_box(box_id=box_id, actor_id=user.id, command_id=command_id)
        number = box.box_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await central_packing_page(request, error=str(exc), user=user, session=session)
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await central_packing_page(request, error="Списание заблокировано ограничениями целостности.", user=user, session=session)
    message = f"Пустая коробка {number} списана."
    return RedirectResponse(url=f"/central/packing?message={quote(message, safe='')}", status_code=303)


@router.get("/central/transfer")
async def central_transfer_page(
    request: Request,
    message: str | None = None,
    error: str | None = None,
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    location = await _central_location(session)
    ready_boxes, destinations, couriers, drafts = [], [], [], []
    if location is not None:
        active_shipment_box = (
            select(ShipmentBox.box_id)
            .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
            .where(
                ShipmentBox.box_id == Box.id,
                Shipment.status.in_(("draft", "in_transit")),
            )
            .exists()
        )
        rows = await session.execute(
            select(Box, func.count(BoxCardMembership.id))
            .join(BoxCardMembership, BoxCardMembership.box_id == Box.id)
            .where(
                Box.current_location_id == location.id,
                Box.status == "active",
                BoxCardMembership.removed_at.is_(None),
                ~active_shipment_box,
            )
            .group_by(Box.id)
            .order_by(Box.created_at.desc())
        )
        ready_boxes = [
            {"id": box.id, "box_number": box.box_number, "card_count": int(count)}
            for box, count in rows.all()
        ]
        destinations = list((
            await session.scalars(
                select(Location).where(
                    Location.kind == "archive",
                    Location.is_active.is_(True),
                ).order_by(Location.kind, Location.name)
            )
        ).all())
        couriers = list((
            await session.scalars(
                select(Courier).where(Courier.is_active.is_(True))
                .order_by(Courier.full_name)
            )
        ).all())
        rows = await session.execute(select(Shipment, Courier).join(Courier, Courier.id == Shipment.courier_id).where(
            Shipment.from_location_id == location.id, Shipment.issued_by == user.id,
            Shipment.status == "draft",
        ).order_by(Shipment.created_at.desc()))
        for shipment, courier in rows.all():
            boxes = list((await session.scalars(select(Box).join(ShipmentBox, ShipmentBox.box_id == Box.id).where(
                ShipmentBox.shipment_id == shipment.id
            ).order_by(Box.box_number))).all())
            drafts.append({"id": shipment.id, "number": shipment.shipment_number,
                           "courier": courier.full_name, "courier_id": courier.id, "boxes": boxes})
    return await _render(
        request, user, session, "postgresql_central_transfer.html",
        ready_boxes=ready_boxes, drafts=drafts, command_key=uuid.uuid4,
        destinations=destinations, couriers=couriers,
        error=error, success=message,
    )


@router.post("/central/transfer/draft")
@router.post("/central/transfer/confirm")
async def central_transfer_confirm(
    request: Request,
    box_id: list[uuid.UUID] = Form(default=[]),
    card_ids: list[uuid.UUID] = Form(default=[]),
    to_location_id: uuid.UUID = Form(...),
    courier_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        source = await _central_location(session)
        if source is None:
            raise ValueError("Локация центрального офиса не настроена")
        target = await session.get(Location, to_location_id)
        if target is None or target.kind != "archive":
            raise ValueError("Из ЦО отправления направляются только в архив")
        if card_ids:
            external = await session.scalar(select(Card.id).where(
                Card.id.in_(card_ids), Card.current_location_id == source.id,
                Card.custody_status != "available",
            ).limit(1))
            if external is not None:
                raise ValueError("Карта передана во внешнюю организацию и недоступна для внутреннего перемещения")
        if not box_id or card_ids:
            raise ValueError("Выберите непустые коробки; отдельные карты сначала упакуйте")
        workflow = PostgreSQLShipmentWorkflow(session)
        root_key = command_id or uuid.uuid4()
        # Stable child keys keep the compound transaction replayable.
        create_key = uuid.uuid5(root_key, 'create')
        shipment = await workflow.create_draft(
            from_location_id=source.id,
            to_location_id=to_location_id,
            courier_id=courier_id,
            issued_by=user.id, command_id=create_key,
        )
        await workflow.edit_box_draft(
            shipment_id=shipment.id, actor_id=user.id, box_ids=box_id,
            courier_id=courier_id, command_id=uuid.uuid5(root_key, 'manifest'),
        )
        is_draft = request.url.path.endswith("/draft")
        if not is_draft:
            await workflow.hand_over(shipment_id=shipment.id, actor_id=user.id,
                                     command_id=uuid.uuid5(root_key, 'handover'))
        number = shipment.shipment_number
        shipment_id = shipment.id
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        message = str(exc) if isinstance(exc, ValueError) else "Отправка заблокирована ограничениями целостности."
        if not wants_html(request):
            return await central_packing_page(request, error=message, user=user, session=session)
        # Source selects presentation only. Both pages rebuild their own scoped lists.
        origin = (await request.form()).get("source")
        page = central_transfer_page if origin == "transfer" else central_packing_page
        reject_field(request, "box_id", message, box_ids=box_id,
                     to_location_id=to_location_id, courier_id=courier_id)
        return await page(request, user=user, session=session)
    message = f"Черновик № {number} сохранён." if is_draft else f"Отправление № {number} передано курьеру."
    return RedirectResponse(
        url=f"/shipments/{shipment_id}?message={quote(message, safe='')}" if is_draft else f"/central/transfer?message={quote(message, safe='')}", status_code=303
    )


@router.post("/central/transfer/draft/{shipment_id}/edit")
@router.post("/central/transfer/draft/{shipment_id}/cancel")
@router.post("/central/transfer/draft/{shipment_id}/handover")
async def central_draft_action(
    request: Request,
    shipment_id: uuid.UUID,
    box_id: list[uuid.UUID] = Form(default=[]),
    courier_id: uuid.UUID | None = Form(None),
    command_id: uuid.UUID | None = Form(None),
    return_to_detail: bool = Form(False),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        workflow = PostgreSQLShipmentWorkflow(session)
        action = request.url.path.rsplit("/", 1)[-1]
        if action == "edit":
            if courier_id is None:
                raise ValueError("Выберите курьера")
            await workflow.edit_box_draft(shipment_id=shipment_id, actor_id=user.id,
                                          box_ids=box_id, courier_id=courier_id, command_id=command_id)
            message = "Черновик обновлён."
        elif action == "cancel":
            await workflow.cancel_draft(shipment_id=shipment_id, actor_id=user.id, command_id=command_id)
            message = "Черновик отменён."
        else:
            await workflow.hand_over(shipment_id=shipment_id, actor_id=user.id, command_id=command_id)
            message = "Отправление передано курьеру."
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        if return_to_detail:
            return RedirectResponse(f"/shipments/{shipment_id}?error=" + quote(str(exc) if isinstance(exc, ValueError) else "Конфликт данных.", safe=""), status_code=303)
        return await central_transfer_page(request, error=str(exc) if isinstance(exc, ValueError)
                                           else "Конфликт данных.", user=user, session=session)
    target = ("/shipments" if action == "cancel" else f"/shipments/{shipment_id}") if return_to_detail else "/central/transfer"
    return RedirectResponse(url=f"{target}?message={quote(message, safe='')}", status_code=303)


@router.get("/central/custody")
async def central_custody_page(
    request: Request,
    error: str | None = None,
    message: str | None = None,
    mode: str = "all",
    selected_card: uuid.UUID | None = None,
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    if mode not in ("all", "local", "external", "transit"):
        raise HTTPException(422)
    location = await _central_location(session)
    cards = []
    history = []
    if location is not None:
        rows = (await session.execute(text("""
            SELECT c.*, (SELECT name FROM branches WHERE id=c.origin_branch_id) AS origin_branch_name, b.box_number, b.in_draft,
                   (c.current_shipment_id IS NOT NULL) AS in_transit,
                   (SELECT max(CASE WHEN s.boxed THEN (
                        SELECT max(e.occurred_at) FROM domain_events e WHERE e.aggregate_type='shipment'
                        AND e.aggregate_id=s.id AND e.event_type='shipment.box_received'
                        AND e.payload->>'box_id'=sc.box_id::text
                        AND NOT EXISTS (SELECT FROM box_receipt_invalidations i WHERE i.receipt_event_id=e.id)
                    ) ELSE coalesce(sc.received_at,s.received_at) END)
                    FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                    WHERE sc.card_id=c.id AND s.to_location_id=:loc) AS accepted_at
            FROM cards c
            LEFT JOIN shipments outgoing ON outgoing.id=c.current_shipment_id
            LEFT JOIN LATERAL (
                SELECT b.box_number, EXISTS (SELECT 1 FROM shipment_boxes sb JOIN shipments sh ON sh.id=sb.shipment_id WHERE sb.box_id=b.id AND sh.status='draft') AS in_draft FROM box_card_memberships m
                JOIN boxes b ON b.id=m.box_id
                WHERE m.card_id=c.id AND m.removed_at IS NULL
                LIMIT 1
            ) b ON true
            WHERE c.status='active' AND
                (c.current_location_id=:loc OR outgoing.from_location_id=:loc)
            ORDER BY c.card_number
        """), {"loc": location.id})).mappings().all() if await _grouped_enabled(session) else []
        if not await _grouped_enabled(session):
            rows = (await session.execute(text("""
                SELECT c.*, NULL AS box_number, false AS in_draft, false AS in_transit,
                       NULL AS accepted_at FROM cards c
                WHERE c.current_location_id=:loc AND c.status='active'
                ORDER BY c.card_number
            """), {"loc": location.id})).mappings().all()
        cards = [c for c in rows if
                 (selected_card is None or c["id"] == selected_card)
                 and (selected_card or mode == "all"
                      or (mode == "transit" and c["in_transit"])
                      or (mode == "external" and c["custody_status"] != "available")
                      or (mode == "local" and not c["in_transit"] and c["custody_status"] == "available"))]
        if selected_card and cards:
            history = (await session.execute(text("""
                SELECT occurred_at,event_type,payload,
                       to_char(NULLIF(payload->'previous_external_custody'->>'external_since','')::timestamptz AT TIME ZONE 'UTC','DD.MM.YYYY HH24:MI') AS external_since_display
                FROM domain_events
                WHERE aggregate_type='card' AND aggregate_id=:id
                  AND event_type='card.external_custody_returned'
                ORDER BY occurred_at DESC,id DESC
            """), {"id": selected_card})).mappings().all()
    if selected_card and not cards:
        raise HTTPException(404)
    responsibility = None
    if selected_card:
        responsibility = (await current_responsibilities(session, Card, [selected_card])).get(selected_card)
    return await _render(
        request, user, session, "postgresql_central_custody.html",
        cards=cards, error=error, success=message, mode=mode,
        selected_card=selected_card, history=history, responsibility=responsibility,
    )


@router.post("/central/custody/mark")
async def central_mark_external(
    request: Request,
    card_id: uuid.UUID | None = Form(None),
    card_ids: list[uuid.UUID] = Form(default=[]),
    custody_status: str = Form(...),
    organization: str = Form(...),
    comment: str = Form(""),
    command_id: uuid.UUID | None = Form(None),
    selected_card: uuid.UUID | None = Form(None),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        ids = sorted(set(card_ids or ([card_id] if card_id else [])), key=str)
        if not ids:
            raise ValueError("Выберите карты")
        if card_ids and not comment.strip():
            raise ValueError("Укажите подробности передачи")
        for ident in ids:
            key = uuid.uuid5(command_id, str(ident)) if command_id and card_ids else command_id
            await PostgreSQLCardCustodyWorkflow(session).mark_external(
                card_id=ident, actor_id=user.id, custody_status=custody_status,
                organization=organization, comment=comment, command_id=key,
            )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await central_custody_page(request, selected_card=selected_card, error=str(exc), user=user, session=session)
    return RedirectResponse("/central/custody?" + (f"selected_card={selected_card}&" if selected_card else "") + "message=Внешнее+хранение+отмечено", status_code=303)


@router.post("/central/custody/return")
async def central_return_external(
    request: Request,
    card_id: uuid.UUID = Form(...),
    comment: str = Form(""),
    command_id: uuid.UUID | None = Form(None),
    selected_card: uuid.UUID | None = Form(None),
    user: User = Depends(central_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        if not comment.strip():
            raise ValueError("Комментарий о возврате обязателен.")
        await PostgreSQLCardCustodyWorkflow(session).return_to_central_office(
            card_id=card_id, actor_id=user.id, comment=comment, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await central_custody_page(request, selected_card=selected_card, error=str(exc), user=user, session=session)
    return RedirectResponse("/central/custody?" + (f"selected_card={selected_card}&" if selected_card else "") + "message=Карта+возвращена+из+внешнего+хранения", status_code=303)

@router.get("/central/receive")
@router.get("/central/receive/grouped")
async def grouped_receive_page(
    request: Request, selected_shipment: uuid.UUID | None = None, message: str | None = None, error: str | None = None,
    period_from: OptionalFilterDate = None, period_to: OptionalFilterDate = None, mode: str = "active",
    user: User = Depends(central_only), session: AsyncSession = Depends(get_pg_session),
):
    if not await _grouped_enabled(session):
        raise HTTPException(404)
    if mode not in ("active", "all", "completed"):
        raise HTTPException(422)
    if selected_shipment:
        from medarchive.routers.postgresql_archive import receive_page
        return await receive_page(request, selected_shipment, message, error, user, session)
    shipments = (await session.execute(text("""
        SELECT s.id,s.shipment_number,s.status,s.handed_over_at,s.created_at,
               coalesce(cs.courier_name, courier.full_name) AS courier_name,s.request_id,r.request_number
        FROM shipments s JOIN locations l ON l.id=s.to_location_id
        LEFT JOIN archive_requests r ON r.id=s.request_id
        LEFT JOIN grouped_fulfillment_courier_snapshot cs ON cs.shipment_id=s.id
        LEFT JOIN couriers courier ON courier.id=s.courier_id
        WHERE l.kind='central_office' AND l.is_active
        AND s.status IN ('in_transit','partially_received','received')
        ORDER BY s.created_at DESC,s.shipment_number
    """))).mappings().all()
    shipments = [s for s in shipments if
                 (not period_from or s["created_at"].date() >= period_from)
                 and (not period_to or s["created_at"].date() <= period_to)
                 and (mode == "all" or (s["status"] == "received") == (mode == "completed"))]
    incoming = []
    for shipment in shipments:
        cards = (await session.execute(text("""
            SELECT sc.received_at IS NOT NULL AND c.current_shipment_id IS DISTINCT FROM sc.shipment_id
            FROM shipment_cards sc JOIN cards c ON c.id=sc.card_id
            WHERE sc.shipment_id=:shipment
        """), {"shipment": shipment["id"]})).scalars().all()
        incoming.append({"shipment": shipment, "cards": cards, "received_count": sum(cards)})
    return await _render(request, user, session, "postgresql_grouped_receive.html",
                         incoming=incoming, error=error, success=message, selected_shipment=None,
                         command_key=uuid.uuid4, period_from=period_from, period_to=period_to, mode=mode)
