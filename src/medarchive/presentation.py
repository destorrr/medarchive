"""Russian UI formats. Only timestamps represent instants, never civil dates."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Krasnoyarsk")

FORMS = {
    "карта": ("карта", "карты", "карт"),
    "коробка": ("коробка", "коробки", "коробок"),
    "позиция": ("позиция", "позиции", "позиций"),
    "заявка": ("заявка", "заявки", "заявок"),
    "отправление": ("отправление", "отправления", "отправлений"),
    "полка": ("полка", "полки", "полок"),
}


def noun(n: int, unit: str) -> str:
    one, few, many = FORMS[unit]
    n = abs(n)
    if 11 <= n % 100 <= 14:
        return many
    if n % 10 == 1:
        return one
    return few if 2 <= n % 10 <= 4 else many


def quantity(n: int, unit: str) -> str:
    return f"{n} {noun(n, unit)}"


def local_time(value: datetime) -> str:
    return value.astimezone(ZONE).strftime("%d.%m.%Y %H:%M") if value else "—"


def civil_date(value: date | str | None) -> str:
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return value
    return value.strftime("%d.%m.%Y") if value else "—"
