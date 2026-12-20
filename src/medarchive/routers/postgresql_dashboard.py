"""PostgreSQL-backed dashboard for the target application surface."""

from __future__ import annotations

import uuid
from itsdangerous import BadData, URLSafeSerializer
from markupsafe import Markup, escape
import re
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from medarchive.feedback import reject_field, wants_html
from medarchive.adapters.postgresql.models import (
    ArchiveRequest,
    ArchiveShelf,
    Box,
    BoxCardMembership,
    BoxPlacement,
    Branch,
    Card,
    CardPlacement,
    Location,
    Shipment,
    ShipmentBox,
    ShipmentCard,
    User,
)
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.services import postgresql_history as history
from medarchive.services.postgresql_responsibility import current_responsibilities
from medarchive.services.postgresql_manifest import manifest_cards


router = APIRouter()

ROLE_LABELS = {
    "branch": "Филиал",
    "central_office": "Центральный офис",
    "archive": "Архив",
    "viewer": "Просмотр",
    "admin": "Администратор",
}



def _dashboard_context(request: Request, user: User, branch_name: str | None) -> dict:
    role_label = ROLE_LABELS.get(user.role, "Пользователь")
    menu_items = [{"url": "/dashboard", "label": "Панель управления"}]
    if user.role == "branch":
        menu_items.extend([
            {"url": "/search", "label": "Поиск"},
            {"url": "/history", "label": "Журнал движений"},
            {"url": "/branch/receive", "label": "Приёмка"},
            {"url": "/packing", "label": "Упаковка коробки"},
        ])
        menu_items.append({"url": "/transfer", "label": "Передача курьеру"})
    if user.role in {"archive", "viewer", "admin", "central_office"}:
        menu_items.extend([
            {"url": "/search", "label": "Поиск"},
            {"url": "/history", "label": "Журнал движений"},
        ])
    if user.role == "central_office":
        menu_items.extend([
            {"url": "/requests/new", "label": "Запросить карты из архива"},
            {"url": "/central/receive", "label": "Приёмка"},
            {"url": "/central/packing", "label": "Упаковка"},
            {"url": "/central/transfer", "label": "Отправка"},
            {"url": "/central/custody", "label": "Внешнее хранение"},
        ])
    if user.role == "archive":
        menu_items.extend([
            {"url": "/receive", "label": "Приёмка"},
            {"url": "/placement", "label": "Размещение"},
            {"url": "/storage", "label": "Хранение"},
            {"url": "/requests", "label": "Заявки"},
        ])
    if user.role == "admin":
        menu_items.append({"url": "/admin", "label": "Администрирование"})
    return {
        "request": request,
        "username": user.username,
        "user_login": user.username,
        "user_full_name": user.full_name or user.username,
        "user_initials": "".join(part[0] for part in (user.full_name or "").split()[:2]).upper()
        or user.username[:1].upper(),
        "user_branch": branch_name or role_label,
        "user_role_pill": role_label,
        "role_label": role_label,
        "menu_items": menu_items,
    }


async def _count(session: AsyncSession, model) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)) or 0)


@router.get("/dashboard")
async def postgresql_dashboard(
    request: Request,
    user: User = Depends(
        require_pg_role("branch", "central_office", "archive", "admin", "viewer")
    ),
    session: AsyncSession = Depends(get_pg_session),
):
    if await session.scalar(text("SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL")):
        return await target_role_home(request, user, session)
    branch_name = None
    if user.branch_id is not None:
        branch_name = await session.scalar(
            select(Branch.name).where(Branch.id == user.branch_id)
        )

    archive_id = await session.scalar(
        select(Location.id).where(
            Location.kind == "archive", Location.is_active.is_(True)
        )
    )
    scope_location_id = None
    if user.role == "branch":
        scope_location_id = await session.scalar(
            select(Location.id).where(
                Location.kind == "branch", Location.branch_id == user.branch_id,
                Location.is_active.is_(True),
            )
        )
    elif user.role in {"central_office", "archive"}:
        scope_location_id = await session.scalar(
            select(Location.id).where(
                Location.kind == user.role, Location.is_active.is_(True)
            )
        )

    if user.role not in {"branch", "central_office", "archive"}:
        total_cards = await _count(session, Card)
        cards_placed = 0
        if archive_id is not None:
            cards_placed = int(
                await session.scalar(
                    select(func.count()).select_from(Card).where(
                        Card.current_location_id == archive_id
                    )
                ) or 0
            )
        cards_in_branch = int(
            await session.scalar(
                select(func.count())
                .select_from(Card)
                .join(Location, Location.id == Card.current_location_id)
                .where(Location.kind == "branch")
            ) or 0
        )
        cards_in_transit = int(
            await session.scalar(
                select(func.count()).select_from(Card).where(
                    Card.current_shipment_id.is_not(None)
                )
            ) or 0
        )
        total_boxes = await _count(session, Box)
        open_requests_query = select(func.count()).select_from(ArchiveRequest).where(
            ArchiveRequest.status.in_(("new", "in_progress"))
        )
    elif scope_location_id is None:
        total_cards = 0
        cards_placed = 0
        cards_in_branch = 0
        cards_in_transit = 0
        total_boxes = 0
        open_requests_query = select(func.count()).select_from(ArchiveRequest).where(False)
    else:
        cards_at_location = int(
            await session.scalar(
                select(func.count()).select_from(Card).where(
                    Card.current_location_id == scope_location_id
                )
            ) or 0
        )
        cards_in_transit = int(
            await session.scalar(
                select(func.count())
                .select_from(ShipmentCard)
                .join(Shipment, Shipment.id == ShipmentCard.shipment_id)
                .where(
                    Shipment.status.in_(("in_transit", "partially_received")),
                    or_(
                        Shipment.from_location_id == scope_location_id,
                        Shipment.to_location_id == scope_location_id,
                    ),
                )
            ) or 0
        )
        total_cards = cards_at_location + cards_in_transit
        cards_placed = cards_at_location if user.role == "archive" else 0
        cards_in_branch = cards_at_location if user.role == "branch" else 0
        boxes_at_location = int(
            await session.scalar(
                select(func.count()).select_from(Box).where(
                    Box.current_location_id == scope_location_id
                )
            ) or 0
        )
        boxes_in_transit = int(
            await session.scalar(
                select(func.count())
                .select_from(ShipmentBox)
                .join(Shipment, Shipment.id == ShipmentBox.shipment_id)
                .where(
                    Shipment.status.in_(("in_transit", "partially_received")),
                    or_(
                        Shipment.from_location_id == scope_location_id,
                        Shipment.to_location_id == scope_location_id,
                    ),
                )
            ) or 0
        )
        total_boxes = boxes_at_location + boxes_in_transit
        open_requests_query = select(func.count()).select_from(ArchiveRequest).where(
            ArchiveRequest.status.in_(("new", "in_progress"))
        )
        if user.role == "central_office":
            open_requests_query = open_requests_query.where(
                ArchiveRequest.requested_by.in_(
                    select(User.id).where(User.role == "central_office")
                )
            )
        elif user.role != "archive":
            open_requests_query = open_requests_query.where(False)

    open_requests = int(await session.scalar(open_requests_query) or 0)

    ctx = _dashboard_context(request, user, branch_name)
    ctx.update({
        "total_cards": total_cards,
        "cards_placed": cards_placed,
        "cards_in_branch": cards_in_branch,
        "cards_in_transit": cards_in_transit,
        "total_boxes": total_boxes,
        "open_requests": open_requests,
    })
    return request.app.state.templates.TemplateResponse(
        request=request, name="dashboard.html", context=ctx
    )


def _card_status(card: Card, location_kind: str | None) -> tuple[str, str]:
    if card.status == "written_off":
        return "Списана", "badge-pending_return"
    if card.custody_status != "available":
        labels = {
            "at_court": ("В суде", "badge-pending_return"),
            "at_insurance": ("В страховой", "badge-pending_return"),
            "at_other": ("Во внешней организации", "badge-pending_return"),
        }
        return labels.get(card.custody_status, ("Статус не определён", "badge-pending_return"))
    if card.current_shipment_id is not None:
        return "В пути", "badge-in_transit"
    if location_kind == "archive":
        return "В архиве", "badge-placed"
    if location_kind == "branch":
        return "В филиале", "badge-in_branch"
    if location_kind == "central_office":
        return "В ЦО", "badge-in_box"
    return card.status, "badge-in_branch"


def _highlight_patient_name(name: str, parts: list[str]) -> Markup:
    chunks = re.split(r"(\s+)", name)
    output = []
    for chunk in chunks:
        normalized = chunk.lower().replace("ё", "е")
        length = max((len(part) for part in parts if normalized.startswith(part)), default=0)
        if length:
            output.append(Markup("<mark>") + escape(chunk[:length]) + Markup("</mark>") + escape(chunk[length:]))
        else:
            output.append(escape(chunk))
    return Markup("").join(output)


async def _search_context(
    session: AsyncSession, user: User, query: str | None
) -> dict:
    query = " ".join((query or "").split())
    cards_out: list[dict] = []
    boxes_out: list[dict] = []
    object_search = user.role == "admin"
    if not query:
        return {"query": query, "cards": cards_out, "boxes": boxes_out, "patient_only": True, "object_search": object_search}

    location_id = None
    if user.role == "branch":
        location_id = await session.scalar(
            select(Location.id).where(
                Location.kind == "branch",
                Location.branch_id == user.branch_id,
                Location.is_active.is_(True),
            )
        )
    elif user.role == "archive":
        location_id = await session.scalar(
            select(Location.id).where(
                Location.kind == "archive", Location.is_active.is_(True)
            )
        )
    elif user.role == "central_office":
        location_id = await session.scalar(
            select(Location.id).where(
                Location.kind == "central_office", Location.is_active.is_(True)
            )
        )
    if user.role in {"branch", "archive", "central_office"} and location_id is None:
        return {"query": query, "cards": cards_out, "boxes": boxes_out, "patient_only": True, "object_search": object_search}

    parts = query.lower().replace("ё", "е").split()
    normalized_name = func.replace(func.lower(Card.full_name), "ё", "е")
    normalized_name = func.trim(func.regexp_replace(normalized_name, "[[:space:]]+", " ", "g"))
    # F48/Q75: each search term is a literal prefix of a name word,
    # regardless of its position. Normalized whitespace defines word boundaries.
    name_filters = [
        or_(normalized_name.startswith(part, autoescape=True),
            normalized_name.contains(" " + part, autoescape=True))
        for part in parts
    ]
    if object_search:
        card_statement = select(Card).where(or_(
            and_(*name_filters), func.lower(Card.card_number) == query.lower(),
        ))
    else:
        card_statement = select(Card).where(*name_filters)
    if location_id is not None:
        visible_shipments = select(Shipment.id).where(
            Shipment.status.in_(("in_transit", "partially_received")),
            or_(
                Shipment.from_location_id == location_id,
                Shipment.to_location_id == location_id,
            ),
        )
        card_statement = card_statement.where(
            or_(
                Card.current_location_id == location_id,
                Card.current_shipment_id.in_(visible_shipments),
            )
        )
    matched_cards = list((await session.scalars(
        card_statement.order_by(normalized_name, Card.card_number, Card.service_year, Card.id)
    )).all())
    card_ids = [card.id for card in matched_cards]
    locations_by_id = {
        item.id: item for item in (await session.scalars(select(Location))).all()
    }

    if object_search:
        matches = (await session.scalars(select(Box).where(
            func.lower(Box.box_number).contains(query.lower(), autoescape=True)
        ).order_by(Box.box_number).limit(50))).all()
        for box in matches:
            location = locations_by_id.get(box.current_location_id)
            boxes_out.append({
                "id": box.id, "box_number": box.box_number,
                "place": location.name if location else None,
                "status_label": "Списана" if box.status == "written_off" else
                                "В пути" if box.current_shipment_id else "На месте хранения",
                "status_badge": "badge-in_transit" if box.current_shipment_id else "badge-neutral",
            })

    membership_rows = []
    if card_ids:
        membership_rows = (
            await session.execute(
                select(BoxCardMembership, Box, BoxPlacement, ArchiveShelf)
                .join(Box, Box.id == BoxCardMembership.box_id)
                .outerjoin(
                    BoxPlacement,
                    (BoxPlacement.box_id == Box.id) & BoxPlacement.removed_at.is_(None),
                )
                .outerjoin(ArchiveShelf, ArchiveShelf.id == BoxPlacement.shelf_id)
                .where(
                    BoxCardMembership.card_id.in_(card_ids),
                    BoxCardMembership.removed_at.is_(None),
                )
            )
        ).all()
    memberships_by_card = {}
    for membership, box, placement, shelf in membership_rows:
        memberships_by_card[membership.card_id] = {
            "box_number": box.box_number,
            "place": f"{shelf.section_name} / {shelf.shelf_name}" if shelf else None,
        }

    card_placements = {}
    if card_ids:
        rows = (
            await session.execute(
                select(CardPlacement, ArchiveShelf)
                .join(ArchiveShelf, ArchiveShelf.id == CardPlacement.shelf_id)
                .where(
                    CardPlacement.card_id.in_(card_ids),
                    CardPlacement.removed_at.is_(None),
                )
            )
        ).all()
        card_placements = {
            placement.card_id: f"{shelf.section_name} / {shelf.shelf_name}"
            for placement, shelf in rows
        }

    can_correct = user.role in {"branch", "central_office", "archive", "admin"} and bool(await session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM user_permissions
            WHERE user_id=:actor AND permission_code='card_correct')
    """), {"actor": user.id}))
    missing_ids = set()
    if card_ids and await session.scalar(text("SELECT to_regclass('public.archive_request_items') IS NOT NULL")):
        missing_ids = set(await session.scalars(text("""
            SELECT card_id FROM archive_request_items WHERE card_id=ANY(CAST(:ids AS uuid[]))
            AND status='not_found' AND reservation_active
        """), {"ids": list(card_ids)}))
    responsibilities = await current_responsibilities(session, Card, card_ids)
    for card in matched_cards:
        responsibility = responsibilities[card.id]
        location = locations_by_id.get(card.current_location_id)
        status_label, status_badge = _card_status(
            card, location.kind if location else None
        )
        if card.id in missing_ids:
            status_label, status_badge = "Не найдена", "badge-lost"
        membership = memberships_by_card.get(card.id, {})
        cards_out.append({
            "id": str(card.id),
            "can_correct": can_correct, "missing": card.id in missing_ids,
            "full_name": _highlight_patient_name(card.full_name, [] if object_search and card.card_number.lower() == query.lower() else parts),
            "card_number": card.card_number,
            "service_year": card.service_year, "origin_branch": card.origin_branch_name,
            "birth_date": card.date_of_birth,
            "phone": card.phone,
            "status_label": status_label,
            "status_badge": status_badge,
            "responsibility": ("Курьер: " if responsibility.subject_kind == "courier" else "")
                + responsibility.subject_name,
            "box_number": membership.get("box_number"),
            "place": membership.get("place") or card_placements.get(card.id)
            or (location.name if location else ("В пути" if card.current_shipment_id else None)),
            "stale": [],
        })

    return {"query": query, "cards": cards_out, "boxes": boxes_out, "patient_only": True, "object_search": object_search}


ADMIN_OBJECT_HEADS = {
    "writeoffs": ["Номер карты", "Инициатор", "Статус", "Дата и время запроса"],
    "cards": ["ФИО", "Номер карты", "Дата рождения", "Телефон", "Местонахождение", "Год", "Филиал происхождения"],
    "boxes": ["Номер коробки", "Размещение", "Статус"],
    "shipments": ["Номер отправления", "Маршрут", "Статус", "Дата и время создания"],
    "requests": ["Номер заявки", "Инициатор", "Статус", "Дата и время создания"],
}
ADMIN_OBJECT_STATUS = {
    "draft": "Черновик", "in_transit": "В пути", "received": "Получено",
    "partially_received": "Частично получено", "cancelled": "Отменено",
    "submitted": "Новая", "processing": "В обработке", "completed": "Исполнена",
    "new": "Новая", "in_progress": "В обработке", "not_found": "Не найдена",
    "exception": "Расхождение",
}


async def _admin_objects(session, registry, query="", selected=None, page=1):
    if registry not in ADMIN_OBJECT_HEADS:
        raise HTTPException(404)
    query = " ".join((query or "").split())
    if registry == "shipments":
        query = query.removeprefix("№").strip()
    page = 1 if selected else max(1, page)
    # All SQL fragments below are fixed by the registry, never supplied by the caller.
    grouped = bool(await session.scalar(text("SELECT to_regclass('public.archive_request_items') IS NOT NULL")))
    numbered = bool(await session.scalar(text("SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='archive_requests' AND column_name='request_number')")))
    request_number = "('P09-' || r.request_number::text)" if numbered else "r.id::text"
    missing_label = """CASE WHEN EXISTS (SELECT FROM public.archive_request_items i
        WHERE i.card_id=c.id AND i.status='not_found' AND i.reservation_active)
        THEN 'Не найдена. Последнее известное хранение — ' ||
            coalesce((SELECT b.box_number || ' · ' FROM public.boxes b WHERE b.id=m.box_id),'')
        ELSE '' END || """ if grouped else ""
    statements = {
        "cards": f"""SELECT c.id,c.full_name,c.card_number,to_char(c.date_of_birth,'DD.MM.YYYY'),coalesce(c.phone,'—'),
            {missing_label} CASE WHEN c.custody_status <> 'available' THEN coalesce(c.external_organization,'Внешняя организация')
            WHEN c.current_shipment_id IS NOT NULL THEN 'В пути'
            ELSE coalesce(bs.section_name || ' / ' || bs.shelf_name, ds.section_name || ' / ' || ds.shelf_name,l.name,'—') END, c.service_year,
            (SELECT name FROM public.branches WHERE id=c.origin_branch_id) FROM public.cards c LEFT JOIN public.locations l ON l.id=c.current_location_id
            LEFT JOIN public.card_placements cp ON cp.card_id=c.id AND cp.removed_at IS NULL
            LEFT JOIN public.archive_shelves ds ON ds.id=cp.shelf_id
            LEFT JOIN public.box_card_memberships m ON m.card_id=c.id AND m.removed_at IS NULL
            LEFT JOIN public.box_placements bp ON bp.box_id=m.box_id AND bp.removed_at IS NULL
            LEFT JOIN public.archive_shelves bs ON bs.id=bp.shelf_id""",
        "boxes": """SELECT b.id,b.box_number,CASE WHEN b.current_shipment_id IS NOT NULL THEN 'В пути'
            ELSE coalesce(s.section_name || ' / ' || s.shelf_name,l.name,'—') END,
            CASE WHEN b.status='written_off' THEN 'Списана' WHEN b.status='under_review' THEN 'На проверке'
            WHEN b.current_shipment_id IS NOT NULL THEN 'В пути' WHEN s.id IS NOT NULL THEN 'Размещена'
            WHEN l.kind='archive' THEN 'Ожидает размещения' ELSE 'На месте хранения' END
            FROM public.boxes b LEFT JOIN public.locations l ON l.id=b.current_location_id
            LEFT JOIN public.box_placements bp ON bp.box_id=b.id AND bp.removed_at IS NULL
            LEFT JOIN public.archive_shelves s ON s.id=bp.shelf_id""",
        "shipments": """SELECT sh.id,'№ ' || sh.shipment_number::text,src.name || ' → ' || dst.name,sh.status,
            to_char(sh.created_at AT TIME ZONE 'Asia/Krasnoyarsk','DD.MM.YYYY HH24:MI') FROM public.shipments sh
            JOIN public.locations src ON src.id=sh.from_location_id JOIN public.locations dst ON dst.id=sh.to_location_id""",
        "writeoffs": """SELECT w.id,c.card_number,
            coalesce((SELECT payload->>'actor_name' FROM domain_events WHERE aggregate_id=w.id
                AND aggregate_type='card_writeoff_request' AND event_type='card_writeoff_request.submitted'
                ORDER BY id LIMIT 1),'Не указан'),
            CASE w.status WHEN 'submitted' THEN 'Подан' WHEN 'processing' THEN 'В работе'
              WHEN 'completed' THEN 'Исполнен' WHEN 'rejected' THEN 'Отклонён' ELSE 'Отменён' END,
            to_char(w.requested_at AT TIME ZONE 'Asia/Krasnoyarsk','DD.MM.YYYY HH24:MI')
            FROM card_writeoff_requests w JOIN cards c ON c.id=w.card_id""",
        "requests": f"""SELECT r.id,{request_number},
            coalesce((SELECT name FROM locations WHERE id=r.requester_location_id),'Центральный офис'),r.status,to_char(r.created_at AT TIME ZONE 'Asia/Krasnoyarsk','DD.MM.YYYY HH24:MI')
            FROM public.archive_requests r""",
    }
    identifiers = {"writeoffs": ("w.id","c.card_number"), "cards": ("c.id", "c.full_name"), "boxes": ("b.id", "b.box_number"),
                   "shipments": ("sh.id", "sh.shipment_number::text"), "requests": ("r.id", request_number)}
    identity, searchable = identifiers[registry]
    params = {"selected": selected, "query": query.lower().replace("ё", "е"),
              "offset": (page-1)*50}
    predicate = f"{identity}=:selected" if selected else f"strpos(replace(lower({searchable}),'ё','е'),:query)>0"
    result = (await session.execute(text(statements[registry] + f" WHERE {predicate} ORDER BY {searchable}, {identity} LIMIT 51 OFFSET :offset"), params)).all()
    rows = []
    for row in result[:50]:
        values = list(row[1:])
        if registry in ("shipments", "requests"):
            values[2] = ADMIN_OBJECT_STATUS.get(values[2], "Статус не определён")
        rows.append({"id": row[0], "values": values})
    ctx = dict(registry=registry, heads=ADMIN_OBJECT_HEADS[registry], rows=rows,
               query=query, page=page, has_next=len(result)>50, selected=selected, composition=[])
    if selected:
        if not rows:
            raise HTTPException(404)
        compositions = {
            "boxes": """SELECT concat_ws(' · ','Медицинская карта',c.service_year,
                (SELECT name FROM branches WHERE id=c.origin_branch_id)),c.card_number FROM public.box_card_memberships m
                JOIN public.cards c ON c.id=m.card_id
                WHERE m.box_id=:selected AND m.removed_at IS NULL""",
            "shipments": """SELECT 'Коробка',b.box_number FROM public.shipment_boxes sb JOIN public.boxes b ON b.id=sb.box_id WHERE sb.shipment_id=:selected""",
            "requests": """SELECT 'Медицинская карта · ' || CASE i.status WHEN 'pending' THEN 'Ожидает обработки' WHEN 'extracted' THEN 'Извлечена' WHEN 'removed_by_central_office' THEN 'Исключена заявителем' WHEN 'removed_by_archive' THEN 'Исключена архивом' WHEN 'not_found' THEN 'Не найдена' WHEN 'issued_pending_receipt' THEN 'Ожидает получения' WHEN 'completed' THEN 'Получена' WHEN 'cancelled' THEN 'Отменена' ELSE i.status END || ' · ' || c.service_year || ' · ' ||
                (SELECT name FROM branches WHERE id=c.origin_branch_id),c.card_number FROM public.archive_request_items i JOIN public.cards c ON c.id=i.card_id WHERE i.request_id=:selected""" if grouped else
                """SELECT 'Медицинская карта',c.card_number FROM public.archive_requests r JOIN public.cards c ON c.id=r.card_id WHERE r.id=:selected""",
        }
        if registry in compositions:
            ctx["composition"] = (await session.execute(text(compositions[registry] + " ORDER BY 1,2"), params)).all()
        if registry == "shipments":
            shipment = await session.get(Shipment, selected)
            packed_cards = await manifest_cards(session, shipment)
            box_ids = {box_id for box_id, _ in packed_cards if box_id is not None}
            box_numbers = dict((await session.execute(
                select(Box.id, Box.box_number).where(Box.id.in_(box_ids))
            )).all()) if box_ids else {}
            ctx["composition"].extend(
                (("Медицинская карта" if box_id is None else
                  "Медицинская карта в коробке " + box_numbers.get(box_id, "—"))
                 + f" · {card.service_year} · {card.origin_branch_name}",
                 card.card_number)
                for box_id, card in packed_cards
            )
    ctx["kind"] = {"writeoffs":"card_writeoff_request","cards":"card","boxes":"box","shipments":"shipment","requests":"archive_request"}[registry]
    return ctx


@router.get("/admin/objects/boxes/{box_id}/cycles/{cycle_id}")
async def admin_box_cycle_detail(
    request: Request,
    box_id: uuid.UUID,
    cycle_id: uuid.UUID,
    user: User = Depends(require_pg_role("admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    raise HTTPException(404, headers=history.HEADERS)


@router.get("/search")
async def postgresql_search_page(
    request: Request,
    query: str | None = None,
    registry: str | None = None,
    selected: uuid.UUID | None = None,
    page: int = 1,
    user: User = Depends(require_pg_role("branch", "archive", "central_office", "viewer", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    ctx = _dashboard_context(request, user, None)
    if user.role == "admin":
        ctx.update(await _admin_objects(session, registry or "cards", query, selected, page))
        return request.app.state.templates.TemplateResponse(request=request, name="admin/postgresql_objects.html", context=ctx)
    ctx.update(await _search_context(session, user, query))
    return request.app.state.templates.TemplateResponse(
        request=request, name="search.html", context=ctx
    )


@router.post("/search/results")
@router.get("/search/results")
async def postgresql_search_results(
    request: Request,
    query: str | None = None,
    registry: str | None = None,
    selected: uuid.UUID | None = None,
    page: int = 1,
    user: User = Depends(require_pg_role("branch", "archive", "central_office", "viewer", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    if request.method == "POST":
        query = str((await request.form()).get("query", ""))
    if user.role == "admin":
        ctx = await _admin_objects(session, registry or "cards", query, selected, page)
        return request.app.state.templates.TemplateResponse(request=request, name="admin/postgresql_objects_rows.html", context=ctx)
    ctx = await _search_context(session, user, query)
    return request.app.state.templates.TemplateResponse(
        request=request, name="search_fragment.html", context=ctx
    )


@router.post("/search")
async def postgresql_search_submit(
    request: Request, query: str = Form(""), registry: str | None = Form(None),
    user: User = Depends(require_pg_role("branch", "archive", "central_office", "viewer", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    return await postgresql_search_page(request, query=query, registry=registry, user=user, session=session)



@router.get("/cards/{card_id}/correct")
async def card_correct_page(
    request: Request, card_id: uuid.UUID, error: str | None = None,
    message: str | None = None,
    user: User = Depends(require_pg_role("branch", "central_office", "archive", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    from medarchive.services.postgresql_card_correction import PostgreSQLCardCorrection, CardCorrectionError
    try:
        card = await PostgreSQLCardCorrection(session).inspect(actor_id=user.id, card_id=card_id)
    except CardCorrectionError as exc:
        raise HTTPException(403, detail=str(exc)) from exc
    ctx = _dashboard_context(request, user, None)
    ctx.update(card=card, error=error, success=message, command_key=uuid.uuid4)
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_card_correct.html", context=ctx)


@router.post("/cards/{card_id}/correct")
async def card_correct_action(
    request: Request, card_id: uuid.UUID, full_name: str = Form(...), birth_date: str = Form(...),
    reason: str = Form(...),
    command_id: uuid.UUID | None = Form(None),
    user: User = Depends(require_pg_role("branch", "central_office", "archive", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    from urllib.parse import urlencode
    from medarchive.services.postgresql_card_correction import PostgreSQLCardCorrection
    path = f"/cards/{card_id}/correct"
    try:
        await PostgreSQLCardCorrection(session).correct(actor_id=user.id, card_id=card_id,
            full_name=full_name, birth_date=birth_date, reason=reason, command_id=command_id)
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        if wants_html(request):
            await session.refresh(user)
            field = "full_name"
            message = str(exc) if isinstance(exc, ValueError) else "Операция не выполнена."
            if not full_name.strip():
                message = "Укажите ФИО пациента."
            elif not reason.strip():
                field, message = "reason", "Укажите причину исправления."
            elif "дату" in message:
                field = "birth_date"
            reject_field(request, field, message, full_name=full_name, birth_date=birth_date, reason=reason)
            return await card_correct_page(request, card_id, user=user, session=session)
        return RedirectResponse(path + "?" + urlencode({"error": str(exc) if isinstance(exc, ValueError)
            else "Операция не выполнена."}), status_code=303)
    return RedirectResponse(path + "?" + urlencode({"message": "Данные карты исправлены."}), status_code=303)


async def target_role_home(request, user, session):
    from medarchive.services.postgresql_dashboard_read import analytics_allowed, queue_summary
    if user.role == "admin":
        return RedirectResponse("/admin", status_code=303)
    if user.role == "branch":
        return RedirectResponse("/packing", status_code=303)
    if user.role not in ("central_office", "archive"):
        raise HTTPException(403)
    location = (await session.execute(text("""
        SELECT id,name FROM locations WHERE kind=:role AND is_active
    """), {"role": user.role})).first()
    tiles = []
    if location:
        if user.role == "central_office":
            row = (await session.execute(text("""
                SELECT
                  (SELECT count(*) FROM archive_requests WHERE requester_location_id=:loc AND status IN ('submitted','processing')) AS requests,
                  (SELECT count(*) FROM shipments WHERE to_location_id=:loc
                    AND status IN ('in_transit','partially_received')) AS incoming,
                  (SELECT count(*) FROM shipments WHERE from_location_id=:loc
                    AND status='draft') AS drafts,
                  (SELECT count(*) FROM shipments WHERE from_location_id=:loc
                    AND status IN ('in_transit','partially_received')) AS outgoing
            """), {"loc": location.id})).one()
            tiles = [("Заявки в архиве", row.requests, "/requests/grouped?work=1"),
                     ("Входящие отправления", row.incoming, "/central/receive/grouped"),
                     ("Черновики отправлений", row.drafts, "/shipments?status=draft"),
                     ("Отправлено в архив", row.outgoing, "/shipments?status=in_transit")]
        else:
            q = await queue_summary(session)
            requests = (await session.execute(text("""
                SELECT count(*) FILTER (WHERE status='submitted') AS submitted,
                       count(*) FILTER (WHERE status='processing') AS processing
                FROM archive_requests
            """))).one()
            incoming = await session.scalar(select(func.count()).select_from(Shipment).where(
                Shipment.to_location_id == location.id,
                Shipment.status.in_(("in_transit", "partially_received", "exception")),
            ))
            tiles = [("Входящих отправлений", incoming, "/receive"),
                     ("Коробок без размещения", q["unplaced"], "/storage?placement=unplaced"),
                     ("Новых заявок", requests.submitted, "/requests/archive/grouped"),
                     ("Заявок в обработке", requests.processing, "/requests/archive/grouped")]
    ctx = _dashboard_context(request, user, location.name if location else None)
    ctx.update(tiles=tiles, analytics_allowed=await analytics_allowed(session, user))
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_role_home.html", context=ctx)


@router.get("/analytics")
async def analytics_page(
    request: Request, days: int = 7, route: str = "all", queue: str = "", page: int = 1,
    user: User = Depends(require_pg_role("branch", "central_office", "archive", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    from medarchive.services.postgresql_dashboard_read import analytics_allowed, queue_summary, movement_series, queue_detail
    if not await analytics_allowed(session, user):
        raise HTTPException(403)
    if not await session.scalar(text("SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL")):
        raise HTTPException(404)
    # Aggregate access is separate from operational object access.
    try:
        series = await movement_series(session, days, route)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    q = await queue_summary(session)
    labels = {"incoming":"Коробки ожидают приёмки архивом",
              "unplaced":"Коробки без размещения",
              "requests":"Заявки в работе",
              "awaiting_co":"Карты ожидают приёмки ЦО"}
    page = max(1,page)
    total, rows = 0, []
    if queue:
        try:
            total, rows = await queue_detail(session,queue,page)
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from exc
    ctx = _dashboard_context(request, user, None)
    ctx.update(days=days, route=route, series=series,
               can_open_storage=True,
               tiles=[(key,label,q[key]) for key,label in labels.items()],
               queue=queue, queue_label=labels.get(queue), queue_total=total,
               queue_rows=rows, page=page, queue_has_next=page*50<total)
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_analytics.html", context=ctx)



@router.get("/analytics/storage")
async def analytics_storage_v5(
    request: Request, view: str = "map", section: str = "", shelf: str = "",
    number: str = "", placement: str = "all", sort: str = "number",
    page: int = 1, box_id: uuid.UUID | None = None,
    user: User = Depends(require_pg_role("admin", "archive", "central_office")),
    session: AsyncSession = Depends(get_pg_session),
):
    from urllib.parse import urlencode
    from medarchive.services.postgresql_dashboard_read import analytics_allowed, storage_rows, storage_detail
    if not await analytics_allowed(session, user):
        raise HTTPException(403)
    if view not in ("map", "table"):
        raise HTTPException(422)
    try:
        rows = await storage_rows(session, section=section, shelf=shelf, number=number,
                                  placement=placement, sort=sort)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    shelves = (await session.execute(text("""
        SELECT section_name,shelf_name,is_active FROM public.archive_shelves
        ORDER BY section_name,shelf_name
    """))).mappings().all()
    sections = sorted({sh["section_name"] for sh in shelves})
    section_counts = {name: sum(row["section_name"] == name for row in rows) for name in sections}
    shelf_counts = {(sh["section_name"], sh["shelf_name"]): sum(
        row["section_name"] == sh["section_name"] and row["shelf_name"] == sh["shelf_name"]
        for row in rows) for sh in shelves}
    detail = await storage_detail(session, box_id) if box_id else None
    if box_id and detail is None:
        raise HTTPException(404)
    page = max(1, page)
    filters = dict(section=section, shelf=shelf, number=number, placement=placement, sort=sort)
    def link(**updates):
        return "/analytics/storage?" + urlencode({**filters, "view":view, **updates})
    ctx = _dashboard_context(request, user, None)
    ctx.update(view=view, filters=filters, shelves=shelves, sections=sections,
               section_counts=section_counts, shelf_counts=shelf_counts,
               rows=rows[(page-1)*50:page*50], total=len(rows),
               placed=sum(row["placement_id"] is not None for row in rows),
               total_cards=sum(row["card_count"] for row in rows),
               detail=detail, page=page, has_next=page*50<len(rows), link=link)
    return request.app.state.templates.TemplateResponse(
        request=request, name="analytics_storage_v5.html", context=ctx,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/storage/occupancy")
@router.get("/storage/occupancy")
@router.get("/storage")
async def storage_page(
    request: Request, view: str = "map", section: str = "", shelf: str = "",
    number: str = "", placement: str = "all", sort: str = "number",
    page: int = 1, box_id: uuid.UUID | None = None,
    user: User = Depends(require_pg_role("archive", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    from urllib.parse import urlencode
    from medarchive.services.postgresql_dashboard_read import storage_rows, storage_detail
    if request.url.path == "/analytics/storage":
        from medarchive.services.postgresql_dashboard_read import analytics_allowed
        if not await analytics_allowed(session, user):
            raise HTTPException(403)
    archive_worklist = request.url.path == "/storage" and user.role == "archive" and not box_id and "view" not in request.query_params
    if archive_worklist and "placement" not in request.query_params:
        placement = "unplaced"
    if view not in ("map", "table"):
        raise HTTPException(422)
    if request.method == "POST":
        form = await request.form()
        section, shelf, placement, number, sort = (
            str(form.get(key, default)) for key, default in (
                ("section", ""), ("shelf", ""), ("placement", "all"), ("number", ""), ("sort", "number")
            )
        )
        try:
            page = int(str(form.get("page", 1)))
        except ValueError:
            raise HTTPException(422, "Некорректная страница")
        view = "table"
    archive_occupancy = request.url.path == "/storage/occupancy" and user.role == "archive"
    try:
        rows = await storage_rows(session, section=section, shelf=shelf,
                                  number=number, placement=placement, sort=sort, search_cards=archive_occupancy)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    detail = await storage_detail(session, box_id) if box_id else None
    if box_id and detail is None:
        raise HTTPException(404)
    shelves = (await session.execute(text("""
        SELECT id,section_name,shelf_name FROM archive_shelves
        WHERE is_active ORDER BY section_name,shelf_name
    """))).mappings().all()
    groups = {}
    for row in rows:
        key = (row["section_name"] or "Без размещения", row["shelf_name"] or "—")
        group = groups.setdefault(key, {"boxes":0,"cards":0})
        group["boxes"] += 1
        group["cards"] += row["card_count"]
    page = max(1,page)
    filters = dict(section=section,shelf=shelf,number=number,placement=placement,sort=sort)
    def link(**updates):
        values = {**filters, "view": view, **updates}
        if archive_occupancy:
            values.pop("number", None)
        return request.url.path + "?" + urlencode(values)
    ctx = _dashboard_context(request,user,None)
    missing_boxes = set()
    if detail and user.role == "archive":
        missing_boxes = set(await session.scalars(text("""
            SELECT m.box_id FROM box_card_memberships m JOIN archive_request_items i ON i.card_id=m.card_id
            WHERE m.removed_at IS NULL AND i.status='not_found' AND i.reservation_active
        """)))
    available_cards = []
    reserved_box = bool(detail and any(card["reserved"] for card in detail["cards"]))
    can_correct_storage = False
    if detail and user.role == "archive":
        can_correct_storage = reserved_box and bool(detail["box"]["placement_id"]) and bool(
            await session.scalar(text("""
                SELECT EXISTS(SELECT 1 FROM user_permissions
                    WHERE user_id=:actor AND permission_code='placement_correct')
            """), {"actor": user.id})
        )
        available_cards = (await session.execute(text("""
            SELECT c.id,c.card_number,c.full_name,c.service_year,br.name AS origin
            FROM cards c JOIN branches br ON br.id=c.origin_branch_id
            JOIN boxes b ON b.id=:box_id AND b.current_location_id=c.current_location_id
            WHERE c.status='active' AND c.custody_status='available' AND c.current_shipment_id IS NULL
              AND (b.service_year IS NULL OR b.service_year=c.service_year)
              AND NOT EXISTS (SELECT 1 FROM box_card_memberships m WHERE m.card_id=c.id AND m.removed_at IS NULL)
              AND NOT EXISTS (SELECT 1 FROM card_placements p WHERE p.card_id=c.id AND p.removed_at IS NULL)
              AND NOT EXISTS (SELECT 1 FROM archive_request_items i WHERE i.card_id=c.id AND i.reservation_active)
              AND NOT EXISTS (SELECT 1 FROM card_writeoff_requests w WHERE w.card_id=c.id AND w.status IN ('submitted','processing'))
              AND NOT EXISTS (SELECT 1 FROM shipment_cards sc JOIN shipments s ON s.id=sc.shipment_id
                  WHERE sc.card_id=c.id AND s.status IN ('draft','in_transit','partially_received') AND sc.received_at IS NULL)
              AND NOT EXISTS (SELECT 1 FROM shipment_boxes sb JOIN shipments s ON s.id=sb.shipment_id
                  WHERE sb.box_id=b.id AND s.status IN ('draft','in_transit','partially_received','exception') AND sb.received_at IS NULL)
            ORDER BY c.full_name,c.card_number,c.service_year,c.id
        """), {"box_id": box_id})).mappings().all()
    occupancy_rows = await storage_rows(session, placement="placed") if archive_occupancy else []
    report_sections = {}
    if archive_occupancy:
        for active_shelf in shelves:
            report_sections.setdefault(active_shelf["section_name"], {})[active_shelf["shelf_name"]] = []
        for row in occupancy_rows:
            report_sections.setdefault(row["section_name"], {}).setdefault(row["shelf_name"], []).append(row)
    ctx.update(error=request.query_params.get("error") if detail else None,
               success=request.query_params.get("message") if detail else None,
               archive_occupancy=archive_occupancy, report_sections=report_sections,
               occupancy_rows=occupancy_rows, occupancy_cards=sum(r["card_count"] for r in occupancy_rows),
               command_key=uuid.uuid4, repack_targets=await storage_rows(session) if detail and user.role == 'archive' else [], view=view, archive_worklist=archive_worklist, worklist_rows=rows, filters=filters, shelves=shelves, groups=groups,
               rows=rows[(page-1)*50:page*50], total=len(rows),
               total_cards=sum(r["card_count"] for r in rows),
               placed=sum(r["placement_id"] is not None for r in rows),
               detail=detail, missing_boxes=missing_boxes, available_cards=available_cards, reserved_box=reserved_box,
               can_correct_storage=can_correct_storage, page=page, has_next=page*50<len(rows), link=link)
    return request.app.state.templates.TemplateResponse(
        request=request,name="postgresql_storage.html",context=ctx)



@router.get("/history")
@router.get("/history/{kind}/{object_id}")
async def object_history(
    request: Request, kind: str | None = None, object_id: uuid.UUID | None = None,
    cursor: str | None = None,
    user: User = Depends(require_pg_role("branch", "archive", "central_office", "admin")),
    session: AsyncSession = Depends(get_pg_session),
):
    if not request.state.history_view:
        raise HTTPException(403, "Просмотр истории недоступен", headers=history.HEADERS)
    ctx = _dashboard_context(request, user, None)
    if request.url.path == "/history":
        kind = None
    ctx.update(history_landing=kind is None, role=user.role)
    if kind:
        title = await history.subject(session, user, kind, object_id)
        if title is None:
            raise HTTPException(404, "Объект не найден", headers=history.HEADERS)
        codec = URLSafeSerializer(request.app.state.config.effective_secret_key,
                                  salt=f"history:{user.id}:{kind}:{object_id}")
        try:
            boundary = codec.loads(cursor) if cursor is not None else None
        except BadData:
            raise HTTPException(400, "Неверная граница страницы", headers=history.HEADERS) from None
        items, more = await history.page(session, user, kind, object_id, boundary)
        ctx.update(subject=title, items=items, more=codec.dumps(more) if more else None)
    return request.app.state.templates.TemplateResponse(
        request=request, name="postgresql_object_history.html", context=ctx, headers=history.HEADERS)
