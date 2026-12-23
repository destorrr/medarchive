# Тестирование

Фактические команды и предусловия определяются pyproject.toml, tests/conftest.py и CI. Python >=3.11; проверенная конфигурация CI Python 3.12.16 / PG16. Только изолированная БД и синтетические данные; тестовые URL и identity проверять, не использовать production. Не запускать очистку неизвестной БД.

Установка dev-зависимостей: `pip install -e '.[dev]'`; Chromium: `python -m playwright install chromium`. После подготовки соответствующей тестовой схемы и окружения: `pytest -q -rs` либо целевой модуль. Не считать простой запуск pytest без подготовленной БД эквивалентом CI: foundation отдельно проверяет историческую схему и целевую чистую БД. Runtime fixtures требуют явных MEDARCHIVE_TEST_PG_ENABLED, MEDARCHIVE_TEST_PG_DATABASE, MEDARCHIVE_TEST_PG_URL и проверяют identity medarchive_runtime.

Обязательные проверки по изменению: unit/HTTP/интеграционные, DB-инварианты и ACL, миграции, конкурентность/rollback/idempotency, браузерные и сквозные сценарии, регрессии. UI сравнивать с утверждёнными прототипами и затронутыми ролями. Физический HID и пользовательская приёмка отдельно.

## CI
- [.github/workflows/postgresql.yml](.github/workflows/postgresql.yml) — PostgreSQL foundation; тесты, чистая схема, browser acceptance, скриншоты, backup/restore.
- [.github/workflows/i01-dedicated-migrator.yml](.github/workflows/i01-dedicated-migrator.yml) — отдельная миграционная роль, ACL/ownership, восстановление и runtime fixtures.

Оба workflow включают ветки `feature/uat-p**` и PR в `feature/uat-refinement`. Исторические тесты 0024i, 0062, 0063 и сценарий интерфейса циклов на 0067 используют отдельную копию принятого приложения P00 на `b1ba968553385d54e3fca7dc8c73dcdf5b08802e`. Старые фикстуры требуют соответствующего ORM. Текущие тесты изменения карт, коробок, заявок, хранения, HTTP и браузера выполняются на чистой 0077. Принятая 0068 воспроизводится отдельно на `0e2ded25`. I01 отдельно проверяет [0067 и восстановление](docs/uat/P00-PREFLIGHT-AND-RECOVERY.md), затем [заполненное обновление и конкуренцию](docs/uat/P01-P02-CARDS-BOXES.md). Затем I01 проверяет [остановку и переход с 0068, сохранность данных и конкурентный резерв](docs/uat/P03-P04-LOGISTICS-REQUESTS.md). Обязательная [регрессия Q15](docs/uat/P07-06A-YEAR.md) включает заполненную 0069 и переходы через 0071 на 0072 с проверкой сохранности данных, отсутствия автоматической выдачи history_view и наличия триггера атрибуции. Далее I01 применяет 0073, 0074, 0075 и 0076 к исторической заполненной базе и повторяет проверку Q15 на 0076; переход этой фикстуры на 0077 не выполняется. Актуальная схема 0077 проверяется отдельно на корректно заполненной базе 0076 сценариями tests.i11_manifest_checks и tests.i11_consistency. Проверять каждый workflow на актуальном SHA.

Источники: [матрица тестов](docs/ux-audit/UX-09-06B-TEST-TRACEABILITY-MATRIX.md), [проект CI](docs/ux-audit/UX-09-06C-CI-AND-TEST-ENVIRONMENTS.md), [DB-инварианты](docs/ux-audit/UX-06-INVARIANTS-DB-TEST-MATRIX.md), [чек-лист UAT](docs/uat/ACCEPTANCE-CHECKLIST.md), [backlog](docs/ux-audit/IMPLEMENTATION-BACKLOG.md).

### UAT-P05

На изолированной тестовой 0077 с синтетическими данными выполнить
`pytest -q tests/routers/test_postgresql_{analytics,packing_integration,grouped_http,writeoff}.py tests/adapters/test_postgresql_box_logistics.py`.
Для Chromium использовать `tests/test_postgresql_ui_browser_workspaces.py::test_target_qr_keyboard_registration_and_packing` и `::test_p05_print` из того же файла. Указать пустой каталог в `MEDARCHIVE_UI_ARTIFACTS`. [Перечень материалов визуальной проверки](docs/uat/P05-UI-PRINT.md). Эти сценарии уже входят в PostgreSQL foundation.

### UAT-P06

[Локальный прогон](docs/uat/LOCAL-UAT-GUIDE.md) — `python scripts/local_uat.py --check` из корня с установленными dev-зависимостями и локальным Docker. Скрипт сам создаёт PG16 на свободном порту и останавливает свой контейнер. Использование существующей БД не требуется. Только текущие шаги 0077 подключают `python -m pytest -p tests.p06_required -q -rs` с перечнем модулей из workflow. Пропущенный тест завершает такой шаг ошибкой. Для [исторических наборов](docs/uat/P06-FINAL-VERIFICATION.md) сохранены отдельные версии приложения и схемы.

### UAT-P07-08

[Контрольный комплект и сценарии](docs/uat/P07-08-REGRESSION.md). Для новой части на отдельной чистой 0077 выполнить `python -m pytest -p tests.p06_required -q -rs tests/p07_permission_matrix.py tests/final_matrix.py`, указав пустой каталог `MEDARCHIVE_FINAL_ARTIFACTS`. Сборщик и печать требуют PyMuPDF 1.26.6. Негативные проверки сборщика запускаются через `python -m pytest -p tests.p06_required -q tests/p07_evidence_checks.py`. Полная сборка из журналов и файлов одного запуска выполняется в Foundation после восстановления. В корне распакованного архива проверить `sha256sum --check SHA256SUMS`. Для материалов в репозитории выполнить такую же команду из `docs/uat/p07/final/`.

### UAT-P08-FIX-01 и P08-FIX-02

[Задача и диагностика](docs/uat/P08-FIX-02.md). Для проверки перехода на 0075 укажите в `MEDARCHIVE_DATABASE_URL` отдельную **пустую** тестовую БД PostgreSQL 16 с ролями из Foundation. Задайте пустой каталог `MEDARCHIVE_PRINT_ARTIFACTS`. Выполните по порядку

```sh
python -m tests.migrations.check_central_receipt
python -m pytest -p tests.p06_required -q -rs tests/printing.py
```

Сценарий создаёт на 0074 две коробки в одной перевозке, принимает одну, сверяет снимки до и после обновления, повторяет команду и принимает вторую уже на 0075. На 0077 повторно сверяет снимок, результат старой команды и обе коробки. Печать проверяет обе формы действующей смешанной коробки из 0074 и отказ для вновь списанной. Для проверки чистого развёртывания используйте другую пустую БД и `alembic upgrade head`.


[Контракт и трассировка](docs/uat/P08-FIX-01.md). На 0077 проверить `tests/adapters/test_postgresql_{box_logistics,protected_grouped}.py` и `tests/routers/test_postgresql_grouped_http.py`. Для отдельной чистой БД со схемой 0077 задать `MEDARCHIVE_DATABASE_URL` и пустой каталог `MEDARCHIVE_P08_ARTIFACTS`, затем выполнить `python -m pytest -p tests.p06_required -q -rs tests/p08.py tests/p08_fix02.py`. Понадобятся Chromium и PyMuPDF. Тест записывает синтетические данные с фиксацией транзакций.

Foundation запускает оба модуля явно и требует JUnit без пропусков. Проверяются гонка двух сессий, 200 карт, исправление результата с повторным извлечением, 315 измерений UI, соответствие всех страниц PDF предпросмотру, полнота строк и границы. Материалы входят в `medarchive-p08` и каталог `p08/` общего комплекта. Штатный прогон `scripts/local_uat.py --check` проверяет пять маршрутов под runtime с восстановлением. Dedicated проверяет миграции и границы полномочий.

Для 0074 обязательны чистый PG16 и обновление с `0073_archive_issue`. На отдельной пустой БД запустить `python -m tests.migrations.check_request_results` для переноса подготовленной выдачи, отправления в пути и завершённой заявки с ненайденной картой. Проверить одновременный подбор разными архивариусами, индивидуальные исключения, запрет неполной подготовки, сохранение места и резерва после отмены и завершения, обнаружение, авторство и нумерацию повторных черновиков, единственность передачи и коррекции приёмки. Негативные проверки вызывают команды напрямую от runtime. Для пяти маршрутов и четырёх ролей использовать синтетические данные. Матрицы `p08` и `final` содержат 21 и 64 состояния по 15 конфигураций с двумя контрольными PNG на состояние. Состав полного прогона и границы ручной проверки приведены в [контракте регрессии](docs/uat/P07-08-REGRESSION.md).

### I11-C01

[Регистрация и резервирование](docs/uat/I11-ACCEPTANCE-PLAN.md#i11-c01--регистрация-и-резервирование-на-0075) входят в обязательный шаг P06 Foundation. Нужны Docker, dev-зависимости и PyMuPDF 1.26.6 для тестов сборщика. Из корня проекта в активном окружении выполните

```sh
python scripts/local_uat.py --check
python -m pytest -p tests.p06_required -q -rs tests/test_q15_year.py tests/p07_evidence_checks.py
```

Первая команда создаёт отдельный кластер PG16. В строке `I11 PG16 0077_manifest_checks` и поле `races` файла `runtime.json` комплекта Foundation `medarchive-p07-08-<SHA>` записаны логины, PID, XID, блокирующий процесс и ответы. В C01-01 порядок участников соответствует двум сотрудникам филиала, в C01-02 первым указан филиал, вторым ЦО. Победитель заранее не задаётся. [Сборщик](scripts/p07_evidence.py) отклоняет неполные пары, совпадение PID или XID, постороннюю роль, отсутствие блокировки и неверные коды. Оба workflow запускаются при push в `feature/i11-c01-concurrency` и при PR в `feature/uat-refinement`. Исторические гонки остаются в Dedicated.

## I11-D01

[Методика и результаты](docs/uat/i11-d01/README.md). На Linux с Python 3.12, PostgreSQL 16 (включая initdb и pg_ctl в PATH), age, nginx, openssl и отдельной tmpfs /dev/shm выполнить из корня под обычным пользователем с dev-зависимостями:

```bash
python -m pytest -p tests.p06_required -q tests/test_auth_config.py tests/test_i11_profiles.py tests/test_i11_backup.py
python -m tests.i11_recovery
python -m tests.i11_load --rounds 5 --report /path/to/new-report.json
```

Foundation выполняет первую команду и проверку age на историческом контуре. Dedicated дополнительно выполняет вторую команду в самостоятельном задании Ubuntu 24.04. Она запускает оба профиля Nginx на временных портах, инъекцию ошибки внешней записи и операторский restore каждого формата на чистом кластере. У пользователя должны быть доступны loopback 127.0.0.1–3 и отдельное устройство /dev/shm. Третья команда — отдельное полное испытание на 200 000 карт. Все вызовы только в изолированной среде без реальных данных. Полная историческая регрессия, P06/C01, Q15, F50/F51 и контрольный комплект остаются обязательными.

## I11-E03A

[Диагностика scan и login](docs/uat/i11-e03a/README.md) · [сырые измерения и EXPLAIN](docs/uat/i11-e03a/evidence/). Отдельная лабораторная работа на 0075. Для воспроизведения использовать отдельный checkout `9af1b62ee30d81dd8f71e691a5443329c68cd8cc`. Из корня проекта в чистом окружении без реквизитов внешних БД, под обычным пользователем с Python 3.12 и dev-зависимостями проекта выполнить

```bash
export PATH="$PWD/.venv/bin:/usr/lib/postgresql/16/bin:$PATH"
python -m alembic heads
python -m tests.i11_performance --out "$PWD/i11-e03a-results"
```

Нужны утилиты PostgreSQL 16, модуль auto_explain, loopback и несколько ГиБ свободного места для временных копий. Для проверки самого сценария добавить `--cards 1000`. Для полного повторения использовать новый каталог и все объёмы по умолчанию. Сценарий самостоятельно поднимает и останавливает временные кластеры, не принимает URL. Создание синтетических историй на 200 000 карт занимает несколько минут. В JSON сохраняются времена в мс и контрольные счётчики, в TXT планы запросов. Сравнение JIT on выполняется при доступном провайдере LLVM. На 200 000 дополнительно выполняется D01 exercise на 185 запросов в каждом доступном режиме. Профилирование запускается вручную вне обычной регрессии. Основание для приёмки изменений кода по-прежнему включает Foundation и Dedicated.

## I11-E03B

[Матрица и порядок блокировок](docs/uat/i11-e03b/design.md) · [Результаты, планы и ограничения](docs/uat/i11-e03b/README.md). Из корня в чистом окружении Python 3.12 с dev-зависимостями, PostgreSQL 16 с auto_explain, без URL внешних БД и под обычным пользователем выполнить

```bash
export PATH="$PWD/.venv/bin:/usr/lib/postgresql/16/bin:$PATH"
python -m alembic heads
python -m tests.i11_consistency
python -m tests.i11_performance --out "$PWD/i11-e03b-results"
```

Ожидается единственная ревизия 0077_manifest_checks. Сценарий согласованности создаёт частный кластер, проверяет 0075, контролируемые гонки, отказ и повтор миграции, восстановление 0075, сравнение решений, P03, конкурентные команды и отказ с полным откатом. Запускается в Dedicated автоматически. Для F50/F51, P06/C01 и Q15 сохранены обязательные шаги Foundation. Ветки push и PR включены в обоих workflow. Для отдельной проверки plaintext и age действуют требования I11-D01.

Длительная нагрузка выполняется отдельно, требуется несколько ГиБ свободного места. Профилировщик создаёт новый каталог. Для одного объёма добавить `--cards 1000`. По умолчанию используются все четыре объёма, JIT off и при наличии провайдера on, по 100 раундов на пять сессий плюс исходная короткая серия на 200 000. Проверить поля integrity, errors, totals и samples_ms в JSON, планы lookup и nested в TXT. Секция offline diagnostic специально содержит глобальную проверку.

## I11-E03B-FIX-01

[Результаты, ограничения и методика](docs/uat/i11-e03b-fix-01/README.md). Условия те же, что для E03B. Каждый запуск создаёт собственный временный кластер. В Dedicated добавлены первые две проверки. Foundation проверяет возврат к редактированию заявки после 409 и отдельно потерю соединения в tests/remaining_workspaces.py.

```bash
python -m tests.i11_fix
python -m tests.i11_bulk
python -m tests.i11_bulk --mode packing --full > packing64.jsonl
python -m tests.i11_bulk --mode packing --full --locks 1024 > packing1024.jsonl
python -m tests.i11_bulk --mode repack --full --locks 1024 > repack.jsonl
python -m tests.i11_bulk --mode shipping --full > shipping.jsonl
python -m tests.i11_bulk --mode shipping --size 1000 > ship1000.jsonl
python -m tests.i11_performance --cards 200000 --out "$PWD/fix-control"
```

Запуск без параметров проверяет весь цикл со 100 картами. Большие серии измеряют в том числе отказы. Проверять stage, sqlstate, delta и consistent в JSONL. Успешный выход измерителя означает завершение диагностики. Первичные результаты содержат статус каждой транзакции. Для независимого сравнения задержек выполнять серии по одной. Тестовые параметры памяти и тайм-аутов относятся только к частным кластерам.


## I11-E03B-FIX-02

[Методика, команды и первичные данные](docs/uat/i11-e03b-fix-02/README.md). На PG16 выполнить `python -m tests.i11_manifest_checks` и `python -m tests.i11_manifest_load --smoke`. Оба шага обязательны в Dedicated. Сравнение 0075 и 0076 осталось в tests.i11_consistency, те же проверки прогоняются и на 0077. Длинные серии выполняются отдельно.
