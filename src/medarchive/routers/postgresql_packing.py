"""PostgreSQL-backed branch packing UI."""

from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    Box,
    BoxCardMembership,
    BoxCycle,
    Card,
    Location,
    Shipment,
    ShipmentBox,
    ShipmentCard,
    User,
)
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow


router = APIRouter()
branch_only = require_pg_role("branch")


async def _packing_context(
    request: Request,
    user: User,
    session: AsyncSession,
    *,
    box_id: uuid.UUID | None = None,
    error: str | None = None,
    success: str | None = None,
) -> dict:
    location = await session.scalar(
        select(Location).where(
            Location.kind == "branch",
            Location.branch_id == user.branch_id,
            Location.is_active.is_(True),
        )
    )
    box = None
    boxes: list[Box] = []
    cards: list[Card] = []
    box_counts = {}
    box_states = {}
    if location is not None:
        statement = select(Box).where(
            Box.current_location_id == location.id,
            Box.status == "active",
        )
        if box_id is None:
            boxes = list((await session.scalars(
                statement.order_by(Box.created_at.desc(), Box.id.desc())
            )).all())
            if boxes:
                counts = await session.execute(
                    select(BoxCycle.box_id, func.count(BoxCardMembership.id))
                    .join(BoxCardMembership, BoxCardMembership.box_cycle_id == BoxCycle.id)
                    .where(BoxCycle.box_id.in_([item.id for item in boxes]),
                           BoxCycle.ended_at.is_(None), BoxCardMembership.removed_at.is_(None))
                    .group_by(BoxCycle.box_id)
                )
                box_counts = dict(counts.all())
        else:
            box = await session.scalar(statement.where(Box.id == box_id))
        visible_ids = [item.id for item in boxes] if box_id is None else ([box.id] if box is not None else [])
        if visible_ids:
            reservations = await session.execute(
                select(ShipmentBox.box_id, Shipment.status)
                .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
                .where(ShipmentBox.box_id.in_(visible_ids),
                       Shipment.status.in_(("draft", "in_transit", "partially_received", "exception")), ShipmentBox.received_at.is_(None))
            )
            box_states = dict(reservations.all())
        if box is not None:
            cards = list((
                await session.scalars(
                    select(Card)
                    .join(BoxCardMembership, BoxCardMembership.card_id == Card.id)
                    .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
                    .where(
                        BoxCycle.box_id == box.id,
                        BoxCycle.ended_at.is_(None),
                        BoxCardMembership.removed_at.is_(None),
                    )
                    .order_by(Card.card_number)
                )
            ).all())

    role_label = "Филиал"
    initials = "".join(part[0] for part in (user.full_name or "").split()[:2]).upper()
    if not initials:
        initials = user.username[:1].upper()
    return {
        "request": request,
        "command_key": uuid.uuid4,
        "username": user.username,
        "user_login": user.username,
        "user_full_name": user.full_name or user.username,
        "user_initials": initials,
        "user_branch": location.name if location else role_label,
        "user_role_pill": role_label,
        "role_label": role_label,
        "menu_items": [
            {"url": "/dashboard", "label": "Панель управления"},
            {"url": "/search", "label": "Поиск"},
            {"url": "/history", "label": "Журнал движений"},
            {"url": "/branch/receive", "label": "Приёмка"},
            {"url": "/cards/register", "label": "Регистрация карт"},
            {"url": "/packing", "label": "Упаковка коробки"},
            {"url": "/transfer", "label": "Передача курьеру"},
        ],
        "location": location,
        "box": box,
        "boxes": boxes,
        "box_counts": box_counts,
        "box_states": box_states,
        "box_locked": box is not None and box.id in box_states,
        "cards": cards,
        "error": error,
        "success": success,
    }


async def _render_packing(
    request: Request,
    user: User,
    session: AsyncSession,
    **kwargs,
):
    query = (kwargs.pop('query', '') or '').strip()
    manual = kwargs.pop('manual', None)
    matches = kwargs.pop('matches', [])
    context = await _packing_context(request, user, session, **kwargs)
    lookup = []
    if query and context["box"] is not None and not context["box_locked"]:
        active_membership = select(BoxCardMembership.card_id).where(
            BoxCardMembership.card_id == Card.id,
            BoxCardMembership.removed_at.is_(None),
        ).exists()
        active_manifest = select(ShipmentCard.card_id).join(
            Shipment, Shipment.id == ShipmentCard.shipment_id
        ).where(
            ShipmentCard.card_id == Card.id,
            Shipment.status.in_(("draft", "in_transit")),
        ).exists()
        normalized = " ".join(query.lower().replace("ё", "е").split())
        name = func.replace(func.lower(Card.full_name), "ё", "е")
        conditions = [
            name.contains(normalized, autoescape=True),
            func.lower(Card.card_number).contains(query.lower(), autoescape=True),
        ]
        digits = "".join(c for c in query if c.isascii() and c.isdigit())
        if digits and all(c.isdigit() or c in "+()- " for c in query):
            conditions.append(func.regexp_replace(Card.phone, "[^0-9]", "", "g").contains(digits, autoescape=True))
        lookup = list((await session.scalars(select(Card).where(
            Card.current_location_id == context["location"].id,
            Card.status == "active",
            Card.custody_status == "available",
            Card.current_shipment_id.is_(None),
            ~active_membership,
            ~active_manifest,
            or_(*conditions),
        ).order_by(Card.full_name, Card.card_number))).all())
    context.update(manual=manual, matches=matches, lookup=lookup, query=query)
    return request.app.state.templates.TemplateResponse(
        request=request, name="components/branch_lookup.html" if request.headers.get("HX-Request") == "true" and request.url.path == "/packing/lookup" else "postgresql_packing.html", context=context
    )


@router.get("/packing")
async def packing_page(
    request: Request,
    box_id: uuid.UUID | None = None,
    message: str | None = None,
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    return await _render_packing(
        request, user, session, box_id=box_id, success=message
    )


@router.post("/packing/new-box")
async def create_box(
    request: Request,
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        location = await session.scalar(
            select(Location).where(
                Location.kind == "branch",
                Location.branch_id == user.branch_id,
                Location.is_active.is_(True),
            )
        )
        if location is None:
            raise ValueError("Для филиала не настроено активное место хранения")
        box = await PostgreSQLShipmentWorkflow(session).create_box(
            location_id=location.id, actor_id=user.id, command_id=command_id
        )
        box_id = box.id
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(request, user, session, error=str(exc))
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session,
            error="Не удалось создать коробку из-за конфликта данных. Повторите попытку.",
        )
    return RedirectResponse(url=f"/packing?box_id={box_id}", status_code=303)


@router.post("/packing/scan-card")
async def scan_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    qr_payload: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        box = await session.scalar(
            select(Box).where(
                Box.id == box_id,
                Box.current_location_id == (
                    select(Location.id).where(
                        Location.kind == "branch",
                        Location.branch_id == user.branch_id,
                        Location.is_active.is_(True),
                    ).scalar_subquery()
                ),
                Box.status == "active",
            )
        )
        if box is None:
            raise ValueError("Коробка не найдена или недоступна в вашем филиале")
        packing = await _packing_context(request, user, session, box_id=box_id)
        if packing["box_locked"]:
            raise ValueError("Коробка недоступна для изменения")
        card, created = await PostgreSQLCardIntakeService(session).register_from_qr(
            payload=qr_payload, actor_id=user.id, command_id=uuid.uuid5(command_id, "register:" + str(box_id)) if command_id else None
        )
        membership_box = await session.scalar(
            select(BoxCycle.box_id)
            .join(BoxCardMembership, BoxCardMembership.box_cycle_id == BoxCycle.id)
            .where(BoxCardMembership.card_id == card.id,
                   BoxCardMembership.removed_at.is_(None), BoxCycle.ended_at.is_(None))
        )
        already_packed = membership_box == box_id
        if not already_packed:
            await PostgreSQLShipmentWorkflow(session).add_card_to_box(
                box_id=box_id, card_id=card.id, actor_id=user.id, command_id=command_id
            )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id, error=str(exc)
        )
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id,
            error="Карта уже обрабатывается или нарушено ограничение БД.",
        )
    message = ("Карта уже находится в этой коробке." if already_packed else
               "Карта зарегистрирована и добавлена в коробку." if created else
               "Карта добавлена в коробку.")
    return RedirectResponse(
        url=f"/packing?box_id={box_id}&message={quote(message, safe='')}", status_code=303
    )


# Old confirmation submissions use the same atomic operation.
router.post("/packing/confirm-card")(scan_card)


@router.post("/packing/manual-card")
async def manual_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_number: str = Form(...),
    full_name: str = Form(...),
    birth_date: str = Form(...),
    phone: str = Form(""),
    confirmed: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    manual = dict(card_number=card_number, full_name=full_name,
                  birth_date=birth_date, phone=phone)
    try:
        context = await _packing_context(request, user, session, box_id=box_id)
        if context["box"] is None or context["box_locked"]:
            raise ValueError("Коробка недоступна для изменения")
        card, matches = await PostgreSQLCardIntakeService(session).register_manual(
            actor_id=user.id, confirmed=confirmed, command_id=uuid.uuid5(command_id, "register:" + str(box_id)) if command_id else None, **manual
        )
        if card is None:
            return await _render_packing(request, user, session, box_id=box_id,
                                         manual=manual, matches=matches)
        await PostgreSQLShipmentWorkflow(session).add_card_to_box(
            box_id=box_id, card_id=card.id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id, manual=manual,
            error=str(exc) if isinstance(exc, ValueError) else "Конфликт данных. Карта не создана.",
        )
    return RedirectResponse(
        url=f"/packing?box_id={box_id}&message={quote('Карта создана и добавлена в коробку.', safe='')}",
        status_code=303,
    )


@router.post("/packing/lookup")
async def packing_lookup(
    request: Request,
    box_id: uuid.UUID = Form(...),
    query: str = Form(...),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    return await _render_packing(request, user, session, box_id=box_id, query=query)


@router.post("/packing/add-existing")
async def add_existing_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        context = await _packing_context(request, user, session, box_id=box_id)
        if context["box"] is None or context["box_locked"]:
            raise ValueError("Коробка недоступна для изменения")
        await PostgreSQLShipmentWorkflow(session).add_card_to_box(
            box_id=box_id, card_id=card_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id,
            error=str(exc) if isinstance(exc, ValueError) else "Карта недоступна для добавления.",
        )
    return RedirectResponse(
        url=f"/packing?box_id={box_id}&message={quote('Карта добавлена в коробку.', safe='')}",
        status_code=303,
    )


@router.post("/packing/remove-card")
async def remove_card(
    request: Request,
    box_id: uuid.UUID = Form(...),
    card_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        context = await _packing_context(request, user, session, box_id=box_id)
        if context["box"] is None or context["box_locked"]:
            raise ValueError("Коробка недоступна для изменения")
        await PostgreSQLShipmentWorkflow(session).remove_card_from_box(
            box_id=box_id, card_id=card_id, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id, error=str(exc)
        )
    return RedirectResponse(
        url=f"/packing?box_id={box_id}&message={quote('Карта извлечена из коробки', safe='')}",
        status_code=303,
    )


@router.post("/packing/write-off-box")
async def write_off_box(
    request: Request, box_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only), session: AsyncSession = Depends(get_pg_session),
):
    try:
        box = await PostgreSQLShipmentWorkflow(session).write_off_box(box_id=box_id, actor_id=user.id, command_id=command_id)
        number = box.box_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(request, user, session, box_id=box_id, error=str(exc))
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(request, user, session, box_id=box_id, error="Списание заблокировано ограничениями целостности.")
    message = f"Пустая коробка {number} списана."
    return RedirectResponse(url=f"/packing?message={quote(message, safe='')}", status_code=303)


async def _render_registration(request, user, session, *, error=None, success=None,
                               manual=None, matches=None):
    context = await _packing_context(request, user, session, error=error, success=success)
    context.update(manual=manual, matches=matches or [])
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_card_intake.html", context=context
    )


@router.get("/cards/register")
async def registration_page(
    request: Request,
    message: str | None = None,
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    return await _render_registration(request, user, session, success=message)


@router.post("/cards/register/qr")
async def register_qr(
    request: Request,
    qr_payload: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        card, created = await PostgreSQLCardIntakeService(session).register_from_qr(
            payload=qr_payload, actor_id=user.id, command_id=command_id
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_registration(
            request, user, session,
            error=str(exc) if isinstance(exc, ValueError) else "Конфликт данных. Карта не создана.",
        )
    message = "Карта зарегистрирована." if created else "Карта уже зарегистрирована."
    return RedirectResponse(url=f"/cards/register?message={quote(message, safe='')}", status_code=303)


@router.post("/cards/register/manual")
async def register_manual(
    request: Request,
    card_number: str = Form(...),
    full_name: str = Form(...),
    birth_date: str = Form(...),
    phone: str = Form(""),
    confirmed: bool = Form(False),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    manual = dict(card_number=card_number, full_name=full_name,
                  birth_date=birth_date, phone=phone)
    try:
        card, matches = await PostgreSQLCardIntakeService(session).register_manual(
            actor_id=user.id, confirmed=confirmed, command_id=command_id, **manual
        )
        if card is None:
            return await _render_registration(request, user, session, manual=manual, matches=matches)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_registration(
            request, user, session, manual=manual,
            error=str(exc) if isinstance(exc, ValueError) else "Конфликт данных. Карта не создана.",
        )
    return RedirectResponse(
        url=f"/cards/register?message={quote('Карта зарегистрирована.', safe='')}", status_code=303
    )
