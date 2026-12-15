"""Q15. The calendar comes from PostgreSQL, never from the browser."""
import re

from sqlalchemy import text
from starlette.datastructures import FormData

from medarchive.domain.service_calendar_v1 import ORGANIZATION_TIMEZONE


CALENDAR_SQL = """
        SELECT extract(year FROM local_now)::int AS year,
               ceil(extract(epoch FROM date_trunc('year', local_now)
                    + interval '1 year' - local_now) * 1000)::bigint AS remaining_ms
        FROM (SELECT statement_timestamp() AT TIME ZONE :zone AS local_now) AS calendar
"""


async def calendar(session):
    return (await session.execute(text(CALENDAR_SQL), {"zone": ORGANIZATION_TIMEZONE})).one()


def parse_year(form: FormData, current: int, *, create: bool) -> int | None:
    modes = form.getlist("packing_mode")
    values = form.getlist("service_year")
    if create and modes == ["mixed"]:
        if values:
            raise ValueError("Для смешанной коробки год не передаётся")
        return None
    if modes and (not create or modes != ["initial"]):
        raise ValueError("Проверьте режим комплектования коробки")
    if len(values) == 1 and isinstance(values[0], str) and re.fullmatch(r"[0-9]{4}", values[0]):
        year = int(values[0])
        if 1900 <= year <= current:
            return year
    raise ValueError(f"Год оказания услуг — четыре цифры от 1900 до {current} включительно")


async def reject_year_override(request):
    for params in (request.query_params, await request.form()):
        if "service_year" in params or "packing_mode" in params:
            raise ValueError("Для этой операции режим коробки и год не передаются")
