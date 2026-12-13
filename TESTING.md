# Тестирование

Фактические команды и предусловия определяются pyproject.toml, tests/conftest.py и CI. Python >=3.11; проверенная конфигурация CI Python 3.12.16 / PG16. Только изолированная БД и синтетические данные; тестовые URL и identity проверять, не использовать production. Не запускать очистку неизвестной БД.

Установка dev-зависимостей: `pip install -e '.[dev]'`; Chromium: `python -m playwright install chromium`. После подготовки соответствующей тестовой схемы и окружения: `pytest -q -rs` либо целевой модуль. Не считать простой запуск pytest без подготовленной БД эквивалентом CI: foundation отдельно проверяет историческую схему и целевую чистую БД. Runtime fixtures требуют явных MEDARCHIVE_TEST_PG_ENABLED, MEDARCHIVE_TEST_PG_DATABASE, MEDARCHIVE_TEST_PG_URL и проверяют identity medarchive_runtime.

Обязательные проверки по изменению: unit/HTTP/интеграционные, DB-инварианты и ACL, миграции, конкурентность/rollback/idempotency, браузерные и сквозные сценарии, регрессии. UI сравнивать с утверждёнными прототипами и затронутыми ролями. Физический HID и пользовательская приёмка отдельно.

## CI
- [.github/workflows/postgresql.yml](.github/workflows/postgresql.yml) — PostgreSQL foundation; тесты, чистая схема, browser acceptance, скриншоты, backup/restore.
- [.github/workflows/i01-dedicated-migrator.yml](.github/workflows/i01-dedicated-migrator.yml) — отдельная миграционная роль, ACL/ownership, восстановление и runtime fixtures.

На dbe399e push-проверки успешны. На момент создания документа фильтры не включают новую UAT-ветку; перед кодом обеспечить их запуск, не считать отсутствие run успехом. Проверять обязательные CI на нужном SHA, PR и актуальность merge; не ослаблять тесты. В документационном пакете тесты приложения не запускались.

Источники: [матрица тестов](docs/ux-audit/UX-09-06B-TEST-TRACEABILITY-MATRIX.md), [проект CI](docs/ux-audit/UX-09-06C-CI-AND-TEST-ENVIRONMENTS.md), [DB-инварианты](docs/ux-audit/UX-06-INVARIANTS-DB-TEST-MATRIX.md), [чек-лист UAT](docs/uat/ACCEPTANCE-CHECKLIST.md), [backlog](docs/ux-audit/IMPLEMENTATION-BACKLOG.md).
