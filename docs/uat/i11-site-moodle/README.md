# I11 — сайт-приёмка МедАрхив на moodle (22.12.2026)

Хост: moodle (192.168.2.92), Ubuntu 24.04.3 LTS, 4 vCPU, 8 ГБ RAM, 249 ГБ диск (151 ГБ свободно), время синхронизировано (UTC-часы ok, TZ Asia/Krasnoyarsk).
Развёртывание: по решению владельца — не ВМ, а каталог `/home/manager/projects/medarchive-i11` (git worktree, ветка `i11-install`).

Версия: SHA `8e622814d0b6e9b5325f9d23b8bc95248c382a2d` (feature/uat-refinement), Alembic head `0075_central_receipt`.
Доступ: http://192.168.2.92:8085/login (nginx HTTP/IP → uvicorn 127.0.0.1:8100 → PG16 127.0.0.1:5432).
Администратор: `admin`, пароль в `i11/etc/admin.pass` (0600, в отчёт не выводится).

## D02 — установка (выполнено)

| Компонент | Как развёрнуто |
|---|---|
| Код | `/home/manager/projects/medarchive-i11`, `.venv`, `pip check` чисто, `alembic heads` → одна голова `0075_central_receipt` |
| PostgreSQL | 16.16 в Docker-контейнере `medarchive-i11-db`, только `127.0.0.1:5432`, том `medarchive-i11-pgdata`, `restart unless-stopped`, pg_hba сужен (SCRAM), `password_encryption=scram-sha-256` |
| БД | `medarchive` из `template0` → `provision-database.sql` (роли `medarchive_owner` NOLOGIN, `medarchive_migrator`, `medarchive_runtime`, `medarchive_backup`) → `alembic upgrade head` под migrator → `grant-backup-read.sql` под owner |
| Админ | первый администратор через CLI (временный URL оператора): на момент установки users=1, cards=0, command_ledger=0 |
| Конфиги | `i11/etc/medarchive.env`, `backup.env` — 0600; production, `MEDARCHIVE_TRANSPORT=http`, `MEDARCHIVE_COOKIE_SECURE=false` (D09), секрет ≥32 символов |
| Сервис | systemd **user**-unit `medarchive-i11.service` (Linger=yes), uvicorn `127.0.0.1:8100`, `--proxy-headers --forwarded-allow-ips=127.0.0.1 --no-access-log`, `Restart=always` |
| Nginx | контейнер `medarchive-i11-proxy` (nginx:alpine, `--network host`): `listen 192.168.2.92:8085`, `allow 192.168.2.0/24; deny all`, `access_log off`, Host-проверка → чужой Host и Host без порта → 421 |

## E01 — работоспособность (выполнено с оговорками)

- Доступ по внутреннему IP: `/login` → 200; вход `admin` → 303 `/admin`, cookie `session` ставится
- Негативные ACL: `medarchive_runtime` — `UPDATE cards` → `42501`, `SET ROLE medarchive_owner` → отказ, `SELECT command_ledger` → `42501`, `SELECT cards` ок; `medarchive_backup` — `SELECT cards` ок, `UPDATE cards` → `42501`
- Авария процесса: `kill -9` uvicorn → systemd перезапустил (RestartSec=5, `NRestarts=1`), `/login` 200 через ~5 с
- Журналы: `--no-access-log`, nginx `access_log off`, в journal только стадии старта; паролей/секретов нет
- Роли (доп.): созданы филиал `UAT-A`, курьер «Курьер UAT», пользователи `uat-branch` (branch), `uat-co` (central_office), `uat-archive` (archive); все входят → 303 `/dashboard`; `/api/admin/*` → 403 Forbidden
- **Не проверено:** полная перезагрузка moodle (общая машина) — unit enabled + Linger=yes

## E02 — резервирование и восстановление (внешний перенос пропущен по решению владельца)

- Локальный дамп: `medarchive-20261222T092126Z.dump` (499 552 B, 0600, 2.96 с, sha256 `ca86479c…`), затем `medarchive-20261222T125019Z.dump` (502 250 B, 3.29 с, sha256 `ae5aba2e…`)
- Внешний каталог в `backup.env` обнулён; локальная фаза — `i11/bin/backup-local.py` (тот же код `create/publish/rotate` из `scripts/backup.py`)
- `pg_restore --list`: 518 строк, TOC 508 записей
- Восстановление `scripts/restore.sh` → `medarchive_restore_dr` (11.9 с), ревизия 0075 → `verify_restore reference medarchive_restore_dr --schema-only` → `PG16/0075_central_receipt, exact catalog, ACL and denials OK`
- **Не проверено:** внешний mount/перенос, имитация недоступности хранилища, ротация внешняя, hourly timer (локальные копии — вручную)

## E03 — нагрузка (выполнено)

`python -m tests.i11_load --rounds 5 --report i11/e03-load.json`; PG 16.16 (Ubuntu), Python 3.12.3; 200 000 карт, 2 000 коробок, 20 филиалов, 30 пользователей, 5 сессий.
Первый прогон упал на финале из-за отсутствующего `llvmjit.so` (локальный PG16 под LLVM 17); повтор с `-c jit=off` — успешен.

| Показатель | Значение |
|---|---|
| Запросов | 185 за 29,08 с → **6,36 req/s** |
| Ошибки | **0** (`errors: {}`) |
| Целостность | **OK**, `inconsistent: 0`; карт/регистраций/членств/QR/упаковок 200 025, событий 418 610, принято 80, committed 25 |
| Задержки | p50 115,78 мс · p95 4584,03 мс · p99 4905,01 мс |
| По операциям p50/p95 | login 1517,7/2319,4 мс · search 198,2/471,7 · packing 94,0/466,5 · shipments 88,5/249,9 · history 118,7/297,1 · denied 40,3/186,4 · **scan 4473,5/4905,0** · replay 87,7/162,7 · logout 28,1/50,3 |
| Размер БД | 511 466 519 Б (≈488 МиБ) |
| Recovery plaintext | бэкап 11,42 с; restore 32,84 с; с проверками 123,84 с |
| Recovery age | бэкап 13,61 с; restore 38,89 с; с проверками 126,56 с |

Замечание: хвост задержек целиком формирует `scan` (4,5–5,0 с); это требует отдельного разбора плана запроса.

## E04 — репетиция обновления и аварийного возврата (выполнено)

1. Контрольная копия до работ: `medarchive-20261222T125019Z.dump`, sha256 `ae5aba2e…`; восстановлена в изолированную `medarchive_restore_e04` (11,9 с) и сверена: `verify_restore reference medarchive_restore_e04 --schema-only` → OK
2. Preflight Q15 (`scripts/q15_preflight.py`) на рабочей и восстановленной БД: rc 0, `blockers 0`, ревизия 0075
3. Обновление (репетиция процедуры): stop сервиса (0 с) → `alembic upgrade head` под migrator (1,4 с, уже head → no-op) → `alembic current` = `0075_central_receipt` → повторный `grant-backup-read.sql` → start + smoke `/login` 200 (5 с); итого ~9 с
4. Аварийный возврат (без downgrade/stamp): временный экземпляр поднят на восстановленной БД `medarchive_restore_e04` (порт 8101) → `/login` 200 за 2,3 с → вход `admin` → 303 `/admin`, cookie `session`; штатный сервис возвращён (200); итого 7,2 с

Цели: RPO 1 ч — локальная копия ~3,3 с (при работающем hourly-таймере достижимо; таймер сейчас не включён). RTO 4 ч — фактически ~12–20 с на том же хосте (restore + переключение).

## Ограничения и отклонения (реестр остатка)

1. Нет root-доступа на moodle: PostgreSQL в Docker; env/секреты в `i11/etc` (0600), а не `/etc/medarchive`; user-unit, а не системный; нет системных пользователей `medarchive`/`medarchive-backup`.
2. nginx в контейнере на порту 8085 (порт 80 занят существующими nginx-контейнерами), Host канонический `192.168.2.92:8085`.
3. Внешнее хранилище и внешний перенос отложены решением владельца: `MEDARCHIVE_BACKUP_EXTERNAL_DIR=` пуст; E02 проверен только в локальной части.
4. `age` использовался только в нагрузочном сценарии (`i11/opt/usr/bin/age`); рабочий backup-профиль — `plaintext` (временное D16/D18).
5. Полная перезагрузка moodle не выполнялась; автозапуск подтверждён только enabled unit + Linger.
6. Настоящей новой версии для обновления нет — репетиция `upgrade head` была no-op на той же голове; перекат схемы проверялся при установке из пустой БД (0001→0075).
7. Отдельно: тестовый кластер i11_load требовал `jit=off` из-за отсутствия libLLVM-17 (только для локального PG16 в `i11/opt`).
8. Остаточные объекты: БД `reference`, `medarchive_restore_dr`, `medarchive_restore_e04` в кластере `medarchive-i11-db` (изолированные, приложение к ним не подключено); старая UAT-БД `medarchive-db` (5433) и стенд 8690 не затронуты.

## F — что осталось для итоговой приёмки

- Независимое ревью экранов/PDF/доказательств и пользовательская приёмка владельца
- Решение по внешнему хранилищу (mount) и hourly timer
- Разбор `scan` p95 4,9 с; вопрос о допуске реальных данных и переходе на HTTPS (D14/D20)
- Отдельное решение о выпуске (G)
