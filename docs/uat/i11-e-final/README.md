# I11-E-FINAL — завершение эксплуатационной приёмки МедАрхив (moodle)

Дата: 23.12.2026. Хост: moodle, 192.168.2.92. Ветка отчёта: `feature/i11-e-final` от контрольного SHA `eecb07ab2ced8b156b2c10d139a831e888c7dc0a` (feature/uat-refinement). Проверенный SHA: `eecb07ab2ced8b156b2c10d139a831e888c7dc0a`.

Только синтетические данные. Общий сервер moodle не перезагружался. Соседние сервисы не затрагивались. E03C исключён владельцем; E03D принят; бизнес-правила, роли, маршруты, интерфейс, авторизация/bcrypt/throttling не менялись; I11-F/G не начинались.

## Состояние стенда

- Стенд: `/home/manager/projects/medarchive-i11` (ветка `feature/i11-e-final`), Python 3.12.3 `.venv`, PostgreSQL 16.16 в контейнере `medarchive-i11-db` (`127.0.0.1:5432`, том `medarchive-i11-pgdata`, `restart=unless-stopped`, `max_locks_per_transaction=1024`), Alembic `0077_manifest_checks`.
- Приложение: user-unit `medarchive-i11.service` (uvicorn `127.0.0.1:8100`, `Restart=always`, `RestartSec=5`, enabled, Linger=yes); прокси-контейнер `medarchive-i11-proxy` (nginx:alpine, `192.168.2.92:8085`); HTTP `http://192.168.2.92:8085/login` → 200.
- Конфигурация/секреты: `i11/etc/*` (0600). Внешнее тестовое хранилище: sshfs на OnlyOffice 192.168.2.37 (`i11/backup/external` → `~/medarchive-external`, `archives` 0700; sshfs из `i11/opt/usr/bin/sshfs`, ключ `i11/etc/onlyoffice_ed25519` 0600), user-unit `medarchive-external-mount.service`.
- Резервное копирование: user-units `medarchive-backup.service` / `medarchive-backup.timer` (hourly, Persistent=true), `MEDARCHIVE_BACKUP_MODE=plaintext` (D16/D18), локальный каталог `i11/backup/local` (0700), внешний — `i11/backup/external/archives`.

## EF-01 — автоматический запуск: **PASS (частично, см. блокер)**

| Проверка | Результат |
|---|---|
| Актуальность версии | `git fetch origin`; `eecb07ab` = вершина `origin/feature/uat-refinement`; рабочая копия стенда переключена на ветку `feature/i11-e-final` от этого SHA; ревизия БД `0077`; `/login` 200 |
| systemd enable / linger / restart | unit enabled (`UnitFileState=enabled`), `Linger=yes`, `Restart=always`, `RestartSec=5` |
| Автозапуск PostgreSQL и nginx | docker `enabled`/active; контейнеры `medarchive-i11-db`, `medarchive-i11-proxy` с `restart=unless-stopped`; внутренний SIGTERM postgres → контейнер перезапущен политикой за 2 с, БД готова за 3 с, HTTP 200 |
| Порядок запуска и готовность зависимостей | при старте приложения с остановленной БД: startup падает `ConnectionRefusedError`, systemd перезапускает каждые 5 с; после `docker start` БД приложение поднялось само, `/login` 200 через 1.5 с после готовности БД (NRestarts=1) |
| Восстановление после остановки процесса | `kill -9` uvicorn → systemd перезапустил (NRestarts 0→1), HTTP 200 через 7.2 с |
| Восстановление после перезапуска компонентов | `docker restart medarchive-i11-db` → pg готов 1.7 с, `/login` 200; `docker restart medarchive-i11-proxy` → HTTP 200 через 2.1 с |
| Полная перезагрузка moodle | **не выполнялась** (общий сервер; отдельного разрешения владельца нет) — остаточный блокер |

Доказательства: [ef01-autostart-config.txt](evidence/ef01-autostart-config.txt), [ef01-kill-restart.txt](evidence/ef01-kill-restart.txt), [ef01-component-restart.txt](evidence/ef01-component-restart.txt), [ef01-dependency-order.txt](evidence/ef01-dependency-order.txt), [ef01-docker-restart-policy.txt](evidence/ef01-docker-restart-policy.txt).

## EF-02 — автоматическое резервное копирование: **PASS**

| Проверка | Результат |
|---|---|
| Таймер hourly | `medarchive-backup.timer` (`OnCalendar=hourly`, `Persistent=true`, enabled); **фактическое срабатывание таймера**: 20:00:06 → `Starting medarchive-backup.service` → `Finished`, result=success, exit=0, 4.06 с |
| Корректное завершение | `local=medarchive-20261223T130006Z.dump bytes=510757`, `external_age_seconds=5`, `duration_seconds=4.061`; последний снимок — `medarchive-20261223T130006Z.dump` на обеих сторонах |
| Пересечение заданий | параллельный запуск → `backup failed: BlockingIOError` (flock LOCK_NB), первое задание success |
| Контрольные суммы | SHA-256 local = external = `dc4ad024…ba976fd`; при переносе скрипт сверяет SHA исходника, временного файла и заново открытого опубликованного файла |
| Права доступа | каталоги 0700, файлы 0600 (manager), внешний `archives` 0700/файлы 0600 на OnlyOffice |
| Поведение при ошибках | при отсутствии mount/ошибке копирования/несовпадении SHA задание падает с ошибкой; новый локальный снимок остаётся; внешние прежние копии не повреждаются; `.partial-*` удаляются |
| Сохранность последней корректной копии | после отказа внешнего хранилища внешний каталог и локальная история не изменены (кроме нового локального снимка), последняя внешняя копия цела |
| Формат | plaintext (решение владельца D16/D18); поддержка `age` в скриптах сохранена |

Доказательства: [ef02-timer-fired.txt](evidence/ef02-timer-fired.txt), [ef02-summary.txt](evidence/ef02-summary.txt), [ef04-concurrent-run.txt](evidence/ef04-concurrent-run.txt), [ef04-external-unavailable.txt](evidence/ef04-external-unavailable.txt), [ef04-negative.txt](evidence/ef04-negative.txt).

## EF-03 — внешнее корпоративное хранилище: **PASS (тестовое хранилище OnlyOffice)**

Владелец указал тестовое внешнее хранилище: Linux-хост OnlyOffice 192.168.2.37. Доступ подтверждён (SSH manager); создан каталог `~/medarchive-external/archives` (0700), смонтирован через sshfs в `i11/backup/external` (unit `medarchive-external-mount.service`, отдельный st_dev, `os.path.ismount`=true, 0700/0600 владельца manager).

| Проверка | Результат |
|---|---|
| Автоматический перенос | `scripts/backup.sh` (unit medarchive-backup.service) переносит дамп во внешний каталог; журнал: `external_age_seconds=5`; в `~/medarchive-external/archives` файл `medarchive-20261223T130006Z.dump` (510 757 B) |
| Целостность копии | SHA-256 совпал на обеих сторонах (`dc4ad024…ba976fd`) |
| Права доступа | `~/medarchive-external` 700 manager:manager, `archives` 700, файл 600 |
| Восстановление из внешней копии | см. EF-05 — восстановление в изолированный PG16 выполнено из файла внешней копии (sshfs) |

Доказательства: [ef02-summary.txt](evidence/ef02-summary.txt), [ef02-timer-fired.txt](evidence/ef02-timer-fired.txt), [ef05-backup-2100.txt](evidence/ef05-backup-2100.txt), [ef05-restore.txt](evidence/ef05-restore.txt), [ef05-summary.txt](evidence/ef05-summary.txt).

## EF-04 — политика хранения и отказоустойчивость: **PASS**

| Проверка | Результат |
|---|---|
| Ротация 48 ч / 30 дн / 12 нед / 12 мес | синтетический набор 180 файлов (часовые 72 с 2 пропусками, дневные 100, недельные, месячные, старые закреплённые): получено 85, удалено 95; почасовые 46 (48 ч, 2 пропуска), 30 дней, 12 недель, 6 месяцев (файлы были только в этих месяцах); защищённые D19/предыдущий/новейший сохранены; окно/пропуски без компенсации |
| Недоступность внешнего хранилища | mount снят → `backup failed: external filesystem is not mounted` (rc=1), локальный снимок создан, внешние файлы не изменены, `.partial` нет |
| Прерванное копирование | ошибка записи посреди файла → исключение, опубликованных файлов 0, `.partial` удалён |
| Повреждение копии | несовпадение SHA-256 → `external checksum mismatch`, публикации нет; подмена байта в опубликованной копии: SHA-256 не совпадает, `pg_restore --list` сам по себе TOC не ломает (rc=0), но восстановление (`restore.sh`) падает rc=1 на повреждённом блоке; одиночная транзакция не оставляет данных |
| Повторный запуск | публикация с тем же именем → `archive timestamp collision` (существующий файл сохранён); повтор после ошибки создаёт новый снимок |
| Недостаток места в изолированном контуре | имитация через RLIMIT_FSIZE (4 КиБ): OSError, публикации нет, `.partial` удалён (реальный диск общего сервера не заполнялся) |

Доказательства: [ef04-synthetic-rotation.txt](evidence/ef04-synthetic-rotation.txt), [ef04-synthetic-rotation.py](evidence/ef04-synthetic-rotation.py), [ef04-negative.txt](evidence/ef04-negative.txt), [ef04-negative.py](evidence/ef04-negative.py), [ef04-external-unavailable.txt](evidence/ef04-external-unavailable.txt), [ef04-concurrent-run.txt](evidence/ef04-concurrent-run.txt), [ef04-corrupted-copy.txt](evidence/ef04-corrupted-copy.txt).

## EF-05 — аварийное восстановление (RPO ≤1 ч, RTO ≤4 ч): **PASS**

Восстановление выполнено из автоматической hourly-копии 21:00 (`medarchive-20261223T140028Z.dump`, внешний sshfs-каталог OnlyOffice) в изолированный кластер PG16 на порту 55432 (локальные бинарники `i11/opt/usr/lib/postgresql/16/bin`, `reference` 0077 уже собран). Стенд `medarchive` не перезагружался и не изменялся, кроме контролируемой операции EF05B до фиксации T_fail.

| Проверка | Результат |
|---|---|
| Автоматическая копия 21:00 | таймер сработал: 21:00:27 → 21:00:31, `local=medarchive-20261223T140028Z.dump bytes=511837`, `external_age_seconds=3`, `duration_seconds=3.653`; SHA-256 local = external = `10cb0b2e…47660`; в архиве 2 карты EF05A и box_id `67c1b126-4499-46fb-afbf-304e8e21f469` |
| Операция после снимка | через HTTP (`/packing/scan-card`, `uat-branch`, Origin `http://192.168.2.92:8085`) создана карта `EF05B-827c59ab` в том же box_id; поиск её находит (21:01:25) |
| T_fail и RPO | `T_fail = 2026-12-23T21:01:30+07:00`; от метки снимка 21:00:28 до T_fail **62 с** (≤1 ч) |
| Восстановление | `scripts/restore.sh` из внешнего файла → `medarchive_restore_ef05`: rc=0, **5,23 с**; ревизия `0077_manifest_checks` |
| Каталог, ACL, запреты | `verify_restore reference medarchive_restore_ef05 --schema-only` → `PG16/0077_manifest_checks, exact catalog, ACL and denials OK` |
| Целостность | `verify_consistency(medarchive_restore_ef05)` → OK |
| Отпечатки и потеря данных | 28 таблиц (PGTZ=UTC): совпадают все, кроме ожидаемых — `cards` 3→2, `box_card_memberships` 3→2, `command_ledger` 11→10, `domain_events` 9→7, `admin_security_audit` 21→20. Фактическая потеря: карта `EF05B-827c59ab`, членство, запись журнала команд, 2 события, запись аудита входа |
| Приложение на восстановленной БД | `ef05-smoke.py medarchive_restore_ef05 8102 EF05A-4e99364d`: приложение готово через 1,86 с; вход admin и uat-branch, `/packing` 200, поиск находит `EF05A-4e99364d`; smoke OK за 3,43 с |
| RTO | восстановление 5,23 с + готовность приложения 1,86 с + smoke 3,43 с — существенно ниже 4 ч |

Примечание: отпечатки снимались с `PGTZ=UTC`; без общей TZ сессии `timestamptz` рендерятся по-разному и md5 таблиц различается без изменения данных. Изолированная БД `medarchive_restore_ef05` оставлена для разбора, стенд `medarchive` не менялся.

Доказательства: [ef05-summary.txt](evidence/ef05-summary.txt), [ef05-backup-2100.txt](evidence/ef05-backup-2100.txt), [ef05-postbackup.txt](evidence/ef05-postbackup.txt), [ef05-stand-fingerprint.txt](evidence/ef05-stand-fingerprint.txt), [ef05-restored-fingerprint.txt](evidence/ef05-restored-fingerprint.txt), [ef05-fingerprint-diff.txt](evidence/ef05-fingerprint-diff.txt), [ef05-restore.txt](evidence/ef05-restore.txt), [ef05-verify-restore.txt](evidence/ef05-verify-restore.txt), [ef05-consistency.txt](evidence/ef05-consistency.txt), [ef05-smoke.txt](evidence/ef05-smoke.txt), скрипты [ef05-cluster-setup.sh](evidence/ef05-cluster-setup.sh), [ef05-create-data.py](evidence/ef05-create-data.py), [ef05-fingerprint.sh](evidence/ef05-fingerprint.sh), [ef05-smoke.py](evidence/ef05-smoke.py), [ef05-create-data.txt](evidence/ef05-create-data.txt).

## EF-06 — инструкция IT-службы: **PASS**

Актуализирована существующая эксплуатационная документация:
- [docs/operations/I11-RUNBOOK.md](../../operations/I11-RUNBOOK.md) — добавлен раздел «Площадка moodle — фактическая эксплуатация (I11-E-FINAL, 23.12.2026)»: рекомендуемая конфигурация, PostgreSQL 16 и `max_locks_per_transaction=1024`, запуск/остановка, обновление/откат, резервное копирование, внешнее хранилище, восстановление, ежемесячная проверка восстановления и проверка перед обновлением схемы, явные ограничения D09/D14/D16/D18/D21–D23.
- [docs/ux-audit/I11-FIRST-DEPLOYMENT.md](../../ux-audit/I11-FIRST-DEPLOYMENT.md) — ссылка на раздел площадки.
- Ограничения не выданы за отсутствие рисков: HTTP, незашифрованные копии, отложенные меры защиты/мониторинг/уведомления и тестовое внешнее хранилище перечислены как принятые временные с фиксацией последствий.
