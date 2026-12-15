"""PostgreSQL-backed branch packing UI."""

from __future__ import annotations

import logging
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select, func, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    Box,
    BoxCardMembership,
    Card,
    Location,
    Shipment,
    ShipmentBox,
    ShipmentCard,
    User,
    UserPermission,
)
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services.service_year import calendar, parse_year, reject_year_override
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService, QRFormatError
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow


router = APIRouter()
branch_only = require_pg_role("branch")


def _scan_error(exc: ValueError) -> str:
    if isinstance(exc, QRFormatError):
        # Only the fixed parser diagnostic, never the payload or exception chain.
        logging.getLogger(__name__).info("QR format: %s", exc)
        return "Не удалось прочитать QR-код медицинской карты. Проверьте код и отсканируйте его ещё раз."
    return str(exc)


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
                    select(BoxCardMembership.box_id, func.count(BoxCardMembership.id))
                    .where(BoxCardMembership.box_id.in_([item.id for item in boxes]),
                            BoxCardMembership.removed_at.is_(None))
                    .group_by(BoxCardMembership.box_id)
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
                    .where(
                        BoxCardMembership.box_id == box.id,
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
            {"url": "/packing", "label": "Упаковка коробки"},
            {"url": "/transfer", "label": "Передача курьеру"},
        ],
        "location": location,
        "box": box,
        "boxes": boxes,
        "box_counts": box_counts,
        "box_states": box_states,
        "can_correct": bool(box and await session.scalar(select(UserPermission.user_id).where(
            UserPermission.user_id == user.id, UserPermission.permission_code == "card_correct"))),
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
            Card.origin_branch_id == user.branch_id,
            Card.service_year == context["box"].service_year if context["box"].packing_mode == "initial" else True,
            Card.status == "active",
            Card.custody_status == "available",
            Card.current_shipment_id.is_(None),
            ~active_membership,
            ~active_manifest,
            or_(*conditions),
        ).order_by(Card.full_name, Card.card_number))).all())
    context.update(manual=manual, matches=matches, lookup=lookup, query=query,
                   calendar=await calendar(session))
    if context["error"] and request.url.path in ("/packing/new-box", "/packing/year"):
        form = await request.form()
        context.update(year_error=True, entered_year=form.get("service_year", ""),
                       entered_reason=form.get("reason", ""), mixed=request.url.path == "/packing/new-box" and form.get("packing_mode") == "mixed")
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
    if request.headers.get("X-Packing-Calendar") == "1":
        year, remaining = await calendar(session)
        return {"year": year, "remaining_ms": remaining}
    return await _render_packing(
        request, user, session, box_id=box_id, success=message
    )


async def _submitted_year(request, session, *, create):
    if {"service_year", "packing_mode"} & request.query_params.keys():
        raise ValueError("Укажите режим и год только в форме")
    return parse_year(await request.form(), (await calendar(session)).year, create=create)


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
        service_year = await _submitted_year(request, session, create=True)
        box = await PostgreSQLShipmentWorkflow(session).create_box(
            service_year=service_year,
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
        await reject_year_override(request)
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
        intake = PostgreSQLCardIntakeService(session)
        card, created = await intake.register_from_qr(
            payload=qr_payload, actor_id=user.id, box_id=box_id, command_id=command_id
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id, error=_scan_error(exc)
        )
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id,
            error="Карта уже обрабатывается или нарушено ограничение БД.",
        )
    message = ("Карта зарегистрирована и добавлена в коробку." if created else
               "Карта уже находится в этой коробке." if intake.registration_code == "already_packed" else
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
        await reject_year_override(request)
        context = await _packing_context(request, user, session, box_id=box_id)
        if context["box"] is None or context["box_locked"]:
            raise ValueError("Коробка недоступна для изменения")
        card, matches = await PostgreSQLCardIntakeService(session).register_manual(
            actor_id=user.id, confirmed=confirmed, box_id=box_id, command_id=command_id, **manual
        )
        if card is None:
            return await _render_packing(request, user, session, box_id=box_id,
                                         manual=manual, matches=matches)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(
            request, user, session, box_id=box_id, manual=manual,
            error=str(exc) if isinstance(exc, ValueError) else "Конфликт данных. Карта не создана.",
        )
    return RedirectResponse(
        url=f"/packing?box_id={box_id}&message={quote('Карта находится в коробке.', safe='')}",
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


@router.post("/packing/year")
async def change_year(request: Request, box_id: uuid.UUID = Form(...),
                      reason: str = Form(""), command_id: uuid.UUID = Form(...),
                      user: User = Depends(branch_only), session: AsyncSession = Depends(get_pg_session)):
    try:
        service_year = await _submitted_year(request, session, create=False)
        await PostgreSQLShipmentWorkflow(session).change_box_year(
            actor_id=user.id, box_id=box_id, service_year=service_year, reason=reason, command_id=command_id)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        return await _render_packing(request, user, session, box_id=box_id,
                                     error=str(exc) if isinstance(exc, ValueError) else "Год не изменён")
    return RedirectResponse(url=f"/packing?box_id={box_id}", status_code=303)


@router.post("/packing/resolve-qr")
async def resolve_qr(request: Request, box_id: uuid.UUID = Form(...), qr_payload: str = Form(...),
                     user: User = Depends(require_pg_role("archive", "branch", "central_office")),
                     session: AsyncSession = Depends(get_pg_session)):
    """Present all eligible UUIDs. The write command rechecks availability under locks."""
    actions = {"branch": "/packing/add-existing", "archive": "/placement/add-card",
               "central_office": "/central/packing/add-card"}
    rows, error = [], None
    try:
        data = PostgreSQLCardIntakeService.parse_payload(qr_payload)
        rows = (await session.execute(text("""
            SELECT c.id,c.service_year,br.name AS branch,l.name AS location
            FROM boxes b JOIN locations l ON l.id=b.current_location_id
            JOIN cards c ON c.current_location_id=l.id JOIN branches br ON br.id=c.origin_branch_id
            WHERE b.id=:box AND b.status='active' AND l.is_active AND l.kind=:role
              AND (l.kind<>'branch' OR (b.packing_mode='mixed' AND l.branch_id=:branch AND c.origin_branch_id=l.branch_id))
              AND (b.service_year IS NULL OR c.service_year=b.service_year)
              AND c.card_number=:card_number AND c.full_name=:full_name AND c.date_of_birth=:birth_date
              AND c.status='active' AND c.custody_status='available' AND c.current_shipment_id IS NULL
              AND NOT EXISTS (SELECT FROM card_placements WHERE card_id=c.id AND removed_at IS NULL)
              AND NOT EXISTS (SELECT FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
                  WHERE sb.box_id=b.id AND s.status IN ('draft','in_transit','partially_received','exception') AND sb.received_at IS NULL)
              AND NOT EXISTS (SELECT FROM box_card_memberships WHERE card_id=c.id AND removed_at IS NULL)
              AND NOT EXISTS (SELECT FROM archive_request_items WHERE card_id=c.id AND reservation_active)
              AND NOT EXISTS (SELECT FROM card_writeoff_requests WHERE card_id=c.id AND status IN ('submitted','processing'))
              AND NOT EXISTS (SELECT FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                  WHERE sc.card_id=c.id AND s.status IN ('draft','in_transit','partially_received') AND sc.received_at IS NULL)
            ORDER BY c.service_year,br.name,c.id
        """), {**data, "box": box_id, "role": user.role, "branch": user.branch_id})).mappings().all()
    except ValueError as exc:
        error = _scan_error(exc)
    return request.app.state.templates.TemplateResponse(request=request, name="components/packing_matches.html",
        context=dict(rows=rows, error=error, action=actions[user.role], box_id=box_id,
                     scan_source=(await request.form()).get("scan_source"), command_key=uuid.uuid4))
