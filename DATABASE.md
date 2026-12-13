# PostgreSQL и модель данных

PostgreSQL — единственная поддерживаемая БД; SQLite удалён. Схема управляется Alembic, миграции в migrations/versions/. На контрольной точке dbe399e последняя ревизия 0067_system_units (подтверждена файлом миграции и ожидаемым head в CI). Фактический head текущей ветки проверять через alembic heads/current в разрешённой среде.

Основные предметные области: карты, коробки, циклы и членство карт, размещение коробок по секциям/полкам, отправления и приёмка, групповые заявки и позиции, пользователи и права, локации, курьеры, история и аудит. Фактические таблицы, столбцы, constraints, функции и ACL определяются миграциями и моделями, а не ранними проектными ER-таблицами.

Сохранять FK/unique/check и межтабличные инварианты, атомарность, порядок блокировок, идемпотентность и append-only историю. Не редактировать исторические миграции, не выполнять stamp, destructive reset или неподтверждённый downgrade. Раздельные owner/migrator/runtime/backup principals; не выдавать runtime произвольный DML критических таблиц.

Источники: [модель UX-06 (проект)](docs/ux-audit/UX-06-TECHNICAL-DATA-MODEL.md), [логическая модель UX-09 (проект)](docs/ux-audit/UX-09-05C-TARGET-RELATIONAL-MODEL.md), [инварианты](docs/ux-audit/UX-06-INVARIANTS-DB-TEST-MATRIX.md), [команды](docs/ux-audit/UX-06-DB-COMMAND-CONTRACTS.md), [план миграций](docs/ux-audit/UX-09-05E-ALEMBIC-MIGRATION-SEQUENCE.md), [журнал реализации](docs/ux-audit/IMPLEMENTATION-PROGRESS.md).

Историческое [руководство PostgreSQL](docs/development/postgresql.md) содержит устаревшие инструкции SQLite/dual-backend; не использовать их. [I11 preflight](docs/ux-audit/I11-DATABASE-PREFLIGHT.md) исторически закрыт по решению об отсутствии существующей БД; фактическое окружение проверяется перед выпуском. Инструкцию первого развёртывания актуализировать по реальному head перед использованием.
