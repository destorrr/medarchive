# Архитектура

Обзор контрольной точки dbe399e; детальные контракты по ссылкам, фактическая реализация — в исходниках.

Python >=3.11, FastAPI, async SQLAlchemy 2.x/asyncpg, Jinja2/HTMX, локальные CSS/JS, PostgreSQL, Alembic. CI использует Python 3.12.16 и PostgreSQL 16. Точка входа src/medarchive/main.py, конфигурация config.py, зависимости dependencies.py.

| Область | Путь |
|---|---|
| HTTP и ролевые интерфейсы | src/medarchive/routers/, templates/, static/ (внутри src/medarchive) |
| Доменные правила и use cases | src/medarchive/domain/, services/ |
| Доступ к данным | src/medarchive/adapters/postgresql/, repositories/ |
| Схема и защищённые команды | migrations/versions/, db/postgresql/ |
| Проверки и эксплуатация | tests/, .github/workflows/, scripts/ |

Критические переходы выполняются защищёнными DB-командами с проверками actor, scope, состояния, идемпотентности и атомарной записью событий; UI не является границей авторизации. Не обходить действующий command boundary.

[P08](docs/uat/P08-OWNER-UAT.md) использует одну модель отправления и два варианта состава в `domain/transport_manifest.py`. В `ordinary_box` единица приёмки — коробка. В `request_cards` единица приёмки — вся выдача. Сервис заявок вызывает команды подготовки и передачи, сервис отправлений — сверки и исправления. История и аналитика читают действующие факты с учётом корректировок. Реестр выдачи использует общий механизм предпросмотра A4.

Источники: [архитектура frontend (исторический проект)](docs/ux-audit/UX-09-02-FRONTEND-ARCHITECTURE.md), [решения DB security](docs/ux-audit/PRODUCT-DECISIONS-DB-SECURITY.md), [контракты команд](docs/ux-audit/UX-06-DB-COMMAND-CONTRACTS.md), [журнал реализации](docs/ux-audit/IMPLEMENTATION-PROGRESS.md), [утверждённые прототипы](docs/ux-audit/UX-08-APPROVED-BASELINE.md). Старые описания dual-backend и однокарточных заявок относятся к исходному прототипу, не к текущему runtime.
