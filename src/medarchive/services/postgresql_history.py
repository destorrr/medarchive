"""Read-only, object-scoped projection of recorded facts. No user-supplied SQL."""

from datetime import datetime
import re
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select, text

from medarchive.adapters.postgresql.models import UserPermission

ZONE = ZoneInfo("Asia/Krasnoyarsk")
PAGE = 50
HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin"}


async def allowed(session, user):
    return user.is_active and (
        user.role == "admin"
        or (
            user.role in {"branch", "archive", "central_office"}
            and bool(
                await session.scalar(
                    select(UserPermission.user_id).where(
                        UserPermission.user_id == user.id, UserPermission.permission_code == "history_view"
                    )
                )
            )
        )
    )


# Object ACL is independent of permission and independent of related objects.
CUSTODY = """
    current_location_id IN (SELECT id FROM unit) OR current_shipment_id IN (
        SELECT id FROM shipments WHERE status IN ('in_transit','partially_received')
        AND (from_location_id IN (SELECT id FROM unit) OR to_location_id IN (SELECT id FROM unit)))
"""
SUBJECTS = {
    "card": ("cards", "'Медицинская карта № ' || card_number || ' · ' || service_year", CUSTODY),
    "box": ("boxes", "'Коробка ' || box_number", CUSTODY),
    "shipment": (
        "shipments",
        "'Отправление № ' || shipment_number",
        """
        (from_location_id IN (SELECT id FROM unit) AND (status <> 'draft' OR issued_by=:actor))
        OR (to_location_id IN (SELECT id FROM unit) AND status NOT IN ('draft','cancelled'))
    """,
    ),
    "archive_request": (
        "archive_requests",
        "'Заявка № ' || request_number",
        """
        (:role='archive' AND status IN ('submitted','processing','completed','cancelled'))
        OR (:role IN ('branch','central_office')
            AND (requester_location_id IN (SELECT id FROM unit)
                 OR (requester_location_id IS NULL AND :role='central_office'))
            AND (requested_by=:actor OR status IN ('submitted','processing','completed','cancelled')))
    """,
    ),
    "card_writeoff_request": (
        "card_writeoff_requests",
        "'Запрос на списание карты № ' || (SELECT card_number FROM cards WHERE id=o.card_id)",
        ":role IN ('central_office','archive')",
    ),
}


async def subjects(session, user, kind, ids):
    """Batch reauthorization for labels and links, never inherited from a parent."""
    if kind not in SUBJECTS or not ids:
        return {}
    table, label, scope = SUBJECTS[kind]
    rows = await session.execute(
        text(f"""
        WITH unit AS (SELECT id FROM locations WHERE kind=:role AND is_active
                      AND (:role <> 'branch' OR branch_id=:branch))
        SELECT o.id, {label} FROM {table} o
        WHERE o.id=ANY(CAST(:ids AS uuid[])) AND (:role='admin' OR ({scope}))
    """),
        dict(role=user.role, branch=user.branch_id, actor=user.id, ids=list(ids)),
    )
    return dict(rows.all())


async def subject(session, user, kind, object_id):
    return (await subjects(session, user, kind, [object_id])).get(object_id)


# A card membership transition is recorded against the card, not the box.
# Compare ordinals per pair, direction and author, never proximity in time.
# An unpaired ledger fact keeps its own timestamp and no inferred actor name.
MEMBERSHIP = """
, ledger AS (
    SELECT m.id, m.card_id, m.box_id, v.stamp, v.actor, v.action,
           row_number() OVER (PARTITION BY m.card_id,m.box_id,v.action,v.actor
                              ORDER BY v.stamp,m.id) AS occurrence
    FROM box_card_memberships m
    CROSS JOIN LATERAL (VALUES (m.added_at,m.added_by,'card.added_to_box'),
                               (m.removed_at,m.removed_by,'card.removed_from_box')) v(stamp,actor,action)
    WHERE v.stamp IS NOT NULL AND m.{column}=:id
), recorded AS (
    SELECT card_id,payload->>'box_id' AS box,action,actor,count(*) AS n FROM facts
    WHERE action IN ('card.added_to_box','card.removed_from_box')
    GROUP BY 1,2,3,4
)
"""
EXTRA = """
    UNION ALL
    SELECT stamp, 0, l.id::text || l.action, l.action, l.actor, '{}'::jsonb, l.card_id
    FROM ledger l LEFT JOIN recorded r ON r.card_id=l.card_id AND r.box=l.box_id::text
      AND r.action=l.action AND r.actor IS NOT DISTINCT FROM l.actor
    WHERE l.occurrence>coalesce(r.n,0)
"""
# The discrepancy command persists registration in its own immutable table.
# Resolution is a separate domain event referencing the discrepancy.
DISCREPANCIES = """
    UNION ALL
    SELECT d.recorded_at,0,d.id::text,'shipment.discrepancy_recorded',d.recorded_by,
           jsonb_build_object('reason_code',d.kind),NULL::uuid
    FROM shipment_discrepancies d
    WHERE d.shipment_id=:id AND NOT EXISTS (
        SELECT FROM facts WHERE action='shipment.discrepancy_recorded'
        AND payload->>'discrepancy_id'=d.id::text)
"""
BOX_EVENTS = """
    OR (aggregate_type='card' AND event_type IN ('card.added_to_box','card.removed_from_box')
        AND payload->>'box_id'=CAST(:id AS uuid)::text)
"""


async def page(session, user, kind, object_id, cursor):
    params = dict(kind=kind, id=object_id, branch=str(user.branch_id), limit=PAGE + 1)
    boundary = ""
    if cursor is not None:
        try:
            date, number, key = cursor.split("|")
            stamp = datetime.fromisoformat(date)
            if not stamp.tzinfo or not number.isdecimal() or len(number) > 19 or int(number) >= 2**63:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Неверная граница страницы", headers=HEADERS) from None
        params.update(stamp=stamp, number=int(number), key=key)
        boundary = "AND (stamp,number,key) < (:stamp,:number,:key)"
    membership = kind in ("card", "box")
    branch_filter = ""
    if user.role == "branch" and membership:
        branch_filter = """
            AND CASE WHEN payload ? 'history_actor' THEN payload#>>'{history_actor,branch}'=:branch
                     ELSE EXISTS (SELECT FROM users u WHERE u.id=f.actor AND u.role='branch'
                          AND u.branch_id::text=:branch
                          AND NOT EXISTS (
                              SELECT FROM admin_security_audit audit
                              WHERE audit.aggregate_type='user' AND audit.aggregate_id=u.id
                                AND audit.occurred_at>=f.stamp
                                AND (audit.event_type='admin.user_role_changed'
                                  OR (audit.event_type='admin.user_updated' AND
                                     audit.payload#>>'{before,branch_id}' IS DISTINCT FROM
                                     audit.payload#>>'{after,branch_id}')))
                          AND (payload->>'location_id' IS NULL OR EXISTS (
                              SELECT FROM locations WHERE id::text=payload->>'location_id'
                              AND branch_id=u.branch_id))) END
        """
    rows = (
        (
            await session.execute(
                text(f"""
        WITH facts AS (
            SELECT occurred_at AS stamp,id AS number,''::text AS key,event_type AS action,
                   actor_user_id AS actor,payload,
                   CASE WHEN aggregate_type='card' THEN aggregate_id END AS card_id
            FROM domain_events WHERE (aggregate_type=:kind AND aggregate_id=:id)
                {BOX_EVENTS if kind == "box" else ""}
        )
        {MEMBERSHIP.format(column=kind + "_id") if membership else ""}
        SELECT f.*,c.card_number,c.service_year,b.name AS origin FROM (
            SELECT * FROM facts {EXTRA if membership else DISCREPANCIES if kind == "shipment" else ""}
        ) f LEFT JOIN cards c ON c.id=f.card_id LEFT JOIN branches b ON b.id=c.origin_branch_id
        WHERE true {branch_filter} {boundary}
        ORDER BY stamp DESC, number DESC, key DESC LIMIT :limit
    """),
                params,
            )
        )
        .mappings()
        .all()
    )
    more = None
    if len(rows) > PAGE:
        last = rows[PAGE - 1]
        more = f"{last.stamp.isoformat()}|{last.number}|{last.key}"
    items = [project(row, kind, user.role) for row in rows[:PAGE]]
    targets = {}
    for row, item in zip(rows[:PAGE], items, strict=True):
        if row.action not in LABELS or not isinstance(row.payload, dict):
            continue
        if kind == "box" and row.card_id:
            targets.setdefault("card", {}).setdefault(row.card_id, []).append(item)
        for related in ("box", "shipment", "card"):
            if related == kind:
                continue
            try:
                ident = UUID(str(row.payload.get(related + "_id")))
            except ValueError:
                continue
            targets.setdefault(related, {}).setdefault(ident, []).append(item)
    for related, group in targets.items():
        visible = await subjects(session, user, related, group)
        for ident, label in visible.items():
            for item in group[ident]:
                item.setdefault("links", []).append((f"/history/{related}/{ident}", label))
        # Shipment participants may read their manifest, not the independent
        # history of a box after it has left their custody.
        if kind == "shipment" and related == "box":
            missing = set(group) - set(visible)
            if missing:
                labels = await session.execute(
                    text("""
                        SELECT b.id, b.box_number FROM shipment_boxes sb
                        JOIN boxes b ON b.id=sb.box_id
                        WHERE sb.shipment_id=:shipment
                          AND sb.box_id=ANY(CAST(:ids AS uuid[]))
                    """),
                    dict(shipment=object_id, ids=list(missing)),
                )
                for ident, number in labels:
                    label = f"Коробка {number}"
                    for item in group[ident]:
                        item["detail"] = " · ".join(filter(None, (label, item["detail"])))
    return items, more


LABELS = {
    "shipment.box_received": "Коробка принята",
    "card.service_year_corrected": "Исправлен год оказания услуг",
    "box.service_year_changed": "Изменён год коробки",
    "archive_request.submitted": "Заявка отправлена в архив",
    "archive_request.processing_resumed": "Выдача возвращена к обработке",
    "archive_request.card_located": "Хранение найденной карты подтверждено",
    "card.located": "Карта найдена в архиве",
    "archive_request.processing_started": "Начата обработка заявки",
    "archive_request.completed": "Заявка исполнена",
    "archive_request.cancelled": "Заявка отменена",
    "shipment.cards_counted": "Сверка отправления с реестром",
    "shipment.receipt_corrected": "Приёмка отправления исправлена",
    "card.receipt_corrected": "Исправлена приёмка отправления",
    "shipment.box_counted": "Сверка с реестром",
    "shipment.box_receipt_corrected": "Приёмка исправлена",
    "shipment.reopened": "Отправление открыто повторно",
    "archive_request.receipt_corrected": "Приёмка выдачи исправлена",
    "shipment.handed_over": "Отправление передано курьеру",
    "shipment.received": "Отправление принято",
    "archive_request.created": "Создана заявка в архив",
    "archive_request.not_found": "Карта не найдена в архиве",
    "box.created": "Создана коробка",
    "box.cycle_started": "Начато использование коробки",
    "box.cycle_closed": "Завершено использование коробки",
    "box.placed_in_archive": "Коробка размещена в архиве",
    "box.removed_from_archive_shelf": "Коробка снята с архивной полки",
    "box.auto_written_off": "Коробка автоматически списана при приёмке в ЦО",
    "box.auto_writeoff_reversed": "Автоматическое списание отменено, состав восстановлен",
    "box.written_off": "Коробка списана",
    "card.added_to_box": "Карта добавлена в коробку",
    "card.removed_from_box": "Карта извлечена из коробки",
    "card.placed_in_archive": "Карта размещена в архиве",
    "card.removed_from_archive_shelf": "Карта снята с архивной полки",
    "card.shipment_handed_over": "Карта передана курьеру",
    "card.shipment_received": "Карта принята получателем",
    "box.shipment_handed_over": "Коробка передана курьеру",
    "box.shipment_received": "Коробка принята получателем",
    "shipment.created": "Создано отправление",
    "shipment.exception_registered": "Зарегистрирован инцидент отправления",
    "shipment.exception_resolved": "Инцидент отправления разрешён",
    "card.external_custody_started": "Карта передана внешней организации",
    "card.external_custody_returned": "Карта возвращена в ЦО",
    "card.corrected": "Исправлены данные карты",
    "card.written_off": "Карта списана",
    "card.restored": "Карта восстановлена",
    "shipment.draft_edited": "Состав черновика изменён",
    "shipment.cancelled": "Отправление отменено",
    "shipment.draft_created": "Создан черновик отправления",
    "shipment.discrepancy_recorded": "Зафиксировано расхождение",
    "shipment.discrepancy_resolved": "Расхождение обработано",
    "shipment.courier_changed": "Курьер изменён",
    "card.registered_manually": "Карта зарегистрирована вручную",
    "card.registered_from_medical_system_qr": "Карта зарегистрирована по QR-коду",
    "box.placement_corrected": "Исправлено размещение коробки",
    "box.moved_in_archive": "Коробка перемещена в архиве",
    "archive_request.item_added": "Карта добавлена в заявку",
    "archive_request.item_extracted": "Карта подготовлена",
    "archive_request.item_marked_not_found": "Карта не найдена",
    "archive_request.item_removed_by_central_office": "Карта исключена заявителем",
    "archive_request.item_removed_by_archive": "Карта исключена архивом",
    "archive_request.item_result_corrected": "Результат исправлен",
    "archive_request.item_received": "Карта получена",
    "card_writeoff_request.submitted": "Запрос на списание подан",
    "card_writeoff_request.processing": "Запрос принят в работу",
    "card_writeoff_request.completed": "Списание выполнено",
    "card_writeoff_request.rejected": "Запрос отклонён",
    "card_writeoff_request.cancelled": "Запрос отменён",
}
REASONS = {
    "wrong_box": "Неверная коробка",
    "erroneous_confirmation": "Ошибочное подтверждение",
    "wrong_shelf": "Неверная полка",
    "unrecorded_move": "Неучтённое перемещение",
    "lost": "Потеря карты",
    "damaged": "Порча",
    "other": "Другое",
    "basis_not_confirmed": "Основание не подтверждено",
    "operation_conflict": "Конфликт операций",
    "missing_box": "Коробка не поступила",
    "extra_box": "Лишняя коробка",
}


def plain(value):
    if isinstance(value, str) and not re.search(r"(?i)[a-f0-9]{8}-[a-f0-9-]{27}|[{}]", value):
        return value.strip()


def project(row, kind, role):
    p = row.payload if isinstance(row.payload, dict) else {}
    snapshot = p.get("history_actor")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    action = row.action
    reason, detail = None, None
    if action in LABELS:
        code = plain(p.get("reason_code"))
        reason = REASONS.get(code)
        if action in (
            "card.corrected",
            "card.restored",
            "card.service_year_corrected",
            "box.service_year_changed",
            "archive_request.cancelled",
            "shipment.cancelled",
            "archive_request.receipt_corrected",
            "shipment.receipt_corrected",
            "card.receipt_corrected",
            "card_writeoff_request.cancelled",
        ):
            reason = plain(p.get("reason")) or reason
    if action in ("card.service_year_corrected", "box.service_year_changed"):
        if all(type(p.get(k)) is int for k in ("before", "after")):
            detail = f"Год оказания услуг: {p['before']} → {p['after']}"
    elif action in ("shipment.box_counted", "shipment.cards_counted") and all(type(p.get(k)) is int for k in ("actual", "expected")):
        detail = f"По реестру {p['expected']}, фактически {p['actual']}"
        if p.get("accepted") is False:
            detail += " · приёмка заблокирована"
        if p.get("composition_mismatch"):
            detail += " · состав расходится"
    elif (
        action == "card.corrected" and isinstance(p.get("before"), dict) and isinstance(p.get("after"), dict)
    ):
        fields = {
            "full_name": "ФИО",
            "date_of_birth": "дата рождения",
            "phone": "телефон",
            "card_number": "номер",
        }
        detail = ", ".join(label for k, label in fields.items() if p["before"].get(k) != p["after"].get(k))
    elif action in ("archive_request.item_marked_not_found", "archive_request.item_removed_by_archive"):
        detail = plain(p.get("comment"))
    elif action.startswith("card_writeoff_request.") and action in LABELS:
        detail = plain(p.get("comment"))
    elif kind == "box" and row.card_number and role == "admin":
        detail = f"Карта № {row.card_number} · {row.service_year} · {row.origin}"
    if action not in LABELS:
        p = {}  # Only the protected snapshot is defined for unknown payloads.
    return dict(
        timestamp=row.stamp.astimezone(ZONE),
        action=LABELS.get(action, "Изменение объекта"),
        actor=plain(p.get("actor_name")) or plain(snapshot.get("name")) or "Исполнитель не указан",
        unit=plain(snapshot.get("unit")) or "Подразделение не указано",
        detail=detail,
        reason=reason,
    )
