# I11 — пункт 5: фактическая PostgreSQL и миграция

**Закрыто 2026-11-29.** Владелец подтвердил: сервис никогда не разворачивался, существующей БД и исторических данных нет. Сценарий ниже сохранён исключительно как историческая справка для будущих обновлений, не является требованием первого выпуска. Первое развёртывание — чистая PostgreSQL 16, Alembic upgrade head (0059_credential_ledger), с выделенными техническими ролями. Чистая миграция проверена CI #1964/#350 на dd3372e. Инвентаризация существующей БД и E3 retained-data clearance неприменимы; ждать доступ к несуществующей БД не требуется. Фактический первый запуск относится к пункту 7.

---

## Исторический условный сценарий (не применяется к первому выпуску)

Рабочая ветка feature/ux-implementation. Целевой head: 0059_credential_ledger. Использовать существующий E3 gate, не создавать дополнительный механизм преобразования.

## Проверка оператором на рабочем сервере

1. Из авторизованного окружения PostgreSQL выполнить read-only проверку версии сервера и текущей миграции. Не передавать пароль, URL подключения, ФИО или строки медицинских карт в чат или GitHub.
2. Если ревизия не 0024i_archive_repack и не 0059_credential_ledger, сначала определить путь миграции на изолированной копии; не выполнять upgrade на рабочей БД в рамках диагностики.
3. Для ревизии 0024i_archive_repack выполнить существующий E3 gate на согласованном стабильном снимке. Ненулевые счётчики требуют предусмотренного E3 согласования, не автоматического удаления. Если БД уже на целевом head, E3 legacy gate неприменим; проверять целевые инварианты и ACL.

Из установленного окружения текущей ветки, с явно заданным оператором MEDARCHIVE_PREFLIGHT_DATABASE_URL (postgresql+asyncpg://, без вывода значения), запустить:

```bash
python - <<'PY'
import asyncio
import json
import os
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from medarchive.adapters.postgresql.reconciliation import inspect_cutover_review

async def main():
    url = os.environ["MEDARCHIVE_PREFLIGHT_DATABASE_URL"]
    if not url.startswith("postgresql+asyncpg://"):
        raise SystemExit("Explicit PostgreSQL URL required")
    engine = create_async_engine(url, echo=False)
    try:
        async with engine.connect() as conn:
            async with conn.begin():
                await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                version = await conn.scalar(text("SHOW server_version_num"))
                revisions = (await conn.scalars(text("SELECT version_num FROM public.alembic_version"))).all()
                report = {"pg16": 160000 <= int(version) < 170000,
                          "revisions": list(revisions)}
                if revisions == ["0024i_archive_repack"] and report["pg16"]:
                    review = await inspect_cutover_review(conn)
                    report.update(e3_clear=review.clear, blockers=dict(review.blockers))
                else:
                    report["e3_clear"] = None
                print(json.dumps(report))
    finally:
        await engine.dispose()

asyncio.run(main())
PY
```

Результат — только версия, ревизия и агрегированные счётчики. Ошибку подключения передавать без строки подключения и чувствительных параметров. E3 clear не является разрешением на миграцию.

## Критерий завершения пункта 5

Фактическая версия и ревизия подтверждены; существующие данные классифицированы по E3; согласованный путь проверен на изолированной копии; нерешённые конфликты отсутствуют или явно согласованы по действующим правилам. Миграция рабочей БД только после проверенного предмиграционного восстановления, остановки писателей и разрешения владельца. Не обходить 0025 guard, не выполнять stamp, destructive reset или неподдерживаемый downgrade.

CI #1962 и #348 подтверждают изолированные миграционные проверки, но не состояние рабочей БД. На момент записи подключение к ней не предоставлено. Пункт 5 открыт. Физический HID и пункты 6–7 остаются в фиксированном перечне.
