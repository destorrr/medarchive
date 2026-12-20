"""PostgreSQL branch-to-destination shipment handover UI."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.presentation import ZONE
from medarchive.adapters.postgresql.models import (
    Box,
    BoxCardMembership,
    Courier,
    Location,
    Shipment,
    ShipmentBox,
    User,
)
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow


router = APIRouter()
branch_only = require_pg_role("branch")


async def _transfer_context(
    request: Request,
    user: User,
    session: AsyncSession,
    *,
    error: str | None = None,
    success: str | None = None,
) -> dict:
    source = await session.scalar(
        select(Location).where(
            Location.kind == "branch",
            Location.branch_id == user.branch_id,
            Location.is_active.is_(True),
        )
    )
    ready_boxes = []
    destinations = []
    couriers = []
    drafts = []
    sent = []
    register = request.query_params.get("register", "all")
    if register not in ("all", "current", "history"):
        register = "all"
    selected_status = request.query_params.get("status", "")
    created_from = request.query_params.get('created_from', '')
    created_to = request.query_params.get('created_to', '')
    if source is not None:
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
            .join(
                BoxCardMembership,
                BoxCardMembership.box_id == Box.id,
            )
            .where(
                Box.current_location_id == source.id,
                Box.status == "active",
                BoxCardMembership.removed_at.is_(None),
                ~active_shipment_box,
            )
            .group_by(Box.id)
            .order_by(Box.created_at.desc())
        )
        ready_boxes = [
            {"id": box.id, "box_number": box.box_number, "card_count": int(count), "mixed": box.packing_mode == "mixed"}
            for box, count in rows.all()
        ]
        destinations = list((
            await session.scalars(
                select(Location)
                .where(
                    Location.kind.in_(("archive", "central_office")),
                    Location.is_active.is_(True),
                )
                .order_by(Location.kind)
            )
        ).all())
        couriers = list((
            await session.scalars(
                select(Courier)
                .where(Courier.is_active.is_(True))
                .order_by(Courier.full_name)
            )
        ).all())

    if source is not None:
        rows = await session.execute(select(Shipment, Courier).join(Courier, Courier.id == Shipment.courier_id).where(
            Shipment.from_location_id == source.id, Shipment.issued_by == user.id,
            Shipment.status == "draft",
        ).order_by(Shipment.created_at.desc()))
        for shipment, courier in rows.all():
            boxes = list((await session.scalars(select(Box).join(ShipmentBox, ShipmentBox.box_id == Box.id).where(
                ShipmentBox.shipment_id == shipment.id
            ).order_by(Box.box_number))).all())
            destination = await session.get(Location, shipment.to_location_id)
            drafts.append({"id": shipment.id, "destination": destination.name, "destination_kind": destination.kind, "number": shipment.shipment_number, "courier": courier.full_name, "courier_id": courier.id, "boxes": boxes, "created_at": shipment.created_at})

    if source is not None:
        from medarchive.routers.postgresql_shipments import _courier_names_at_assignment, _department_name, STATUS_LABELS
        from medarchive.services.postgresql_manifest import manifest_cards
        stmt = select(Shipment, Courier).join(Courier, Courier.id == Shipment.courier_id).where(
            Shipment.from_location_id == source.id, Shipment.status != "draft"
        )
        if register == "current":
            stmt = stmt.where(Shipment.status.notin_(("received", "cancelled")))
        elif register == "history":
            stmt = stmt.where(Shipment.status.in_(("received", "cancelled")))
        if selected_status in STATUS_LABELS and selected_status != "draft":
            stmt = stmt.where(Shipment.status == selected_status)
        for raw, lower in ((created_from, True), (created_to, False)):
            if raw:
                try:
                    boundary = datetime.combine(date.fromisoformat(raw), time.min if lower else time.max, ZONE)
                    stmt = stmt.where(Shipment.created_at >= boundary if lower else Shipment.created_at <= boundary)
                except ValueError:
                    pass
        sent_rows = (await session.execute(stmt.order_by(Shipment.created_at.desc(), Shipment.shipment_number.desc()))).all()
        names = await _courier_names_at_assignment(session, [shipment.id for shipment, _ in sent_rows])
        for shipment, courier in sent_rows:
            target = await session.get(Location, shipment.to_location_id)
            numbers = (await session.scalars(select(Box.box_number).join(
                ShipmentBox, ShipmentBox.box_id == Box.id
            ).where(ShipmentBox.shipment_id == shipment.id).order_by(Box.box_number))).all()
            sent.append(dict(id=shipment.id, number=shipment.shipment_number,
                             created_at=shipment.created_at, courier=names.get(shipment.id, courier.full_name),
                             boxes=numbers, box_count=len(numbers), card_count=len(await manifest_cards(session, shipment)),
                             status=shipment.status, status_label=STATUS_LABELS[shipment.status],
                             source=await _department_name(session, source),
                             destination=await _department_name(session, target)))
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
        "user_branch": source.name if source else "Филиал",
        "user_role_pill": "Филиал",
        "role_label": "Филиал",
        "menu_items": [
            {"url": "/dashboard", "label": "Панель управления"},
            {"url": "/search", "label": "Поиск"},
            {"url": "/history", "label": "Журнал движений"},
            {"url": "/branch/receive", "label": "Приёмка"},
            {"url": "/shipments", "label": "Отправления"},
            {"url": "/packing", "label": "Упаковка коробки"},
            {"url": "/transfer", "label": "Передача курьеру"},
        ],
        "batch_enabled": bool(await session.scalar(text(
            "SELECT to_regprocedure('public.medarchive_shipment_draft_command"
            "(uuid,text,uuid,uuid,uuid,uuid,uuid[],uuid,uuid)') IS NOT NULL"
        ))),
        "ready_boxes": ready_boxes,
        "drafts": drafts,
        "sent": sent,
        "register": register,
        "selected_status": selected_status,
        "created_from": created_from,
        "created_to": created_to,
        "destinations": destinations,
        "couriers": couriers,
        "error": error,
        "success": success,
    }


@router.get("/transfer")
async def transfer_page(
    request: Request,
    message: str | None = None,
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    context = await _transfer_context(
        request, user, session, success=message
    )
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_transfer.html", context=context
    )


async def _recipient(session, source_id, box_ids, supplied):
    """Derive the route from the immutable packing mode, scoped to this branch."""
    if not box_ids or len(set(box_ids)) != len(box_ids):
        raise ValueError("Выберите неповторяющиеся коробки.")
    modes = list(await session.scalars(select(Box.packing_mode).where(
        Box.id.in_(box_ids), Box.origin_location_id == source_id,
    )))
    if len(modes) != len(box_ids) or len(set(modes)) != 1:
        raise ValueError("Выберите коробки филиала с одним направлением.")
    kind = "archive" if modes[0] == "initial" else "central_office"
    target = await session.scalar(select(Location.id).where(Location.kind == kind, Location.is_active.is_(True)))
    if target is None or supplied is not None and supplied != target:
        raise ValueError("Получатель не соответствует назначению коробок.")
    return target


@router.post("/transfer/drafts")
async def create_draft_batch(
    request: Request,
    box_id: list[uuid.UUID] = Form(...),
    box_courier: list[str] = Form(...),
    to_location_id: uuid.UUID | None = Form(None),
    command_id: uuid.UUID = Form(...),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    selected = dict(zip(box_id, box_courier))
    try:
        if len(box_id) != len(box_courier):
            raise ValueError("Проверьте распределение коробок.")
        try:
            assignments = [(box, uuid.UUID(courier)) for box, courier in
                           zip(box_id, box_courier, strict=True) if courier]
        except ValueError as exc:
            raise ValueError("Проверьте назначенных курьеров.") from exc
        source = await session.scalar(select(Location.id).where(
            Location.kind == "branch", Location.branch_id == user.branch_id,
            Location.is_active.is_(True),
        ))
        if source is None:
            raise ValueError("Проверьте активность филиала.")
        to_location_id = await _recipient(session, source, [b for b, _ in assignments], to_location_id)
        drafts = await PostgreSQLShipmentWorkflow(session).create_box_drafts(
            from_location_id=source, to_location_id=to_location_id,
            actor_id=user.id, assignments=assignments, command_id=command_id,
        )
        numbers = ", ".join(str(draft.shipment_number) for draft in drafts)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        reason = str(exc) if isinstance(exc, ValueError) else "Распределение конфликтует с текущим состоянием коробок."
        context = await _transfer_context(
            request, user, session, error=f"Черновики не сохранены. {reason}",
        )
        context.update(assignments=selected, selected_destination=to_location_id)
        return request.app.state.templates.TemplateResponse(
            request=request, name="postgresql_transfer.html", context=context,
            status_code=422 if isinstance(exc, ValueError) else 409,
        )
    return RedirectResponse(
        "/transfer?message=" + quote(f"Сохранены черновики № {numbers}.", safe=""), status_code=303,
    )


@router.post("/transfer/draft")
async def confirm_transfer(
    request: Request,
    box_id: list[uuid.UUID] = Form(...),
    to_location_id: uuid.UUID | None = Form(None),
    courier_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        source = await session.scalar(
            select(Location).where(
                Location.kind == "branch",
                Location.branch_id == user.branch_id,
                Location.is_active.is_(True),
            )
        )
        if source is None:
            raise ValueError("Для филиала не настроено активное место хранения")
        if not box_id:
            raise ValueError("Выберите хотя бы одну коробку")
        to_location_id = await _recipient(session, source.id, box_id, to_location_id)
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
        shipment_number = shipment.shipment_number
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        context = await _transfer_context(request, user, session, error=str(exc))
        return request.app.state.templates.TemplateResponse(
            request=request, name="postgresql_transfer.html",
            context=context, status_code=422,
        )
    except IntegrityError:
        await session.rollback()
        await session.refresh(user)
        context = await _transfer_context(
            request, user, session,
            error="Не удалось передать коробку из-за конфликта данных. Обновите страницу и повторите.",
        )
        return request.app.state.templates.TemplateResponse(
            request=request, name="postgresql_transfer.html",
            context=context, status_code=409,
        )
    message = f"Черновик № {shipment_number} сохранён."
    return RedirectResponse(
        url=f"/transfer?message={quote(message, safe='')}", status_code=303
    )


@router.post("/transfer/draft/{shipment_id}/handover")
@router.post("/transfer/draft/{shipment_id}/cancel")
async def finish_draft(
    request: Request,
    shipment_id: uuid.UUID,
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        workflow = PostgreSQLShipmentWorkflow(session)
        if request.url.path.endswith("/cancel"):
            await workflow.cancel_draft(shipment_id=shipment_id, actor_id=user.id, command_id=command_id)
            message = "Черновик отменён."
        else:
            await workflow.hand_over(shipment_id=shipment_id, actor_id=user.id, command_id=command_id)
            message = "Отправление передано курьеру."
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        context = await _transfer_context(
            request, user, session,
            error=str(exc) if isinstance(exc, ValueError) else "Конфликт данных.",
        )
        return request.app.state.templates.TemplateResponse(
            request=request, name="postgresql_transfer.html", context=context, status_code=422
        )
    return RedirectResponse(url=f"/transfer?message={quote(message, safe='')}", status_code=303)


@router.post("/transfer/draft/{shipment_id}/edit")
async def edit_draft(
    request: Request,
    shipment_id: uuid.UUID,
    box_id: list[uuid.UUID] = Form(...),
    courier_id: uuid.UUID = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(branch_only),
    session: AsyncSession = Depends(get_pg_session),
):
    try:
        await PostgreSQLShipmentWorkflow(session).edit_box_draft(
            shipment_id=shipment_id, actor_id=user.id,
            box_ids=box_id, courier_id=courier_id, command_id=command_id,
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        await session.refresh(user)
        context = await _transfer_context(
            request, user, session,
            error=str(exc) if isinstance(exc, ValueError) else "Конфликт данных.",
        )
        return request.app.state.templates.TemplateResponse(
            request=request, name="postgresql_transfer.html", context=context, status_code=422
        )
    return RedirectResponse(
        url=f"/transfer?message={quote('Черновик обновлён.', safe='')}", status_code=303
    )
