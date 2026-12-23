# I11-D01 · Первая установка на Ubuntu Server 24.04 LTS

Это инструкция для IT после разрешения владельца. D–F требуют испытаний и приёмки, G — отдельного разрешения. [Решения D01–D26](../uat/I11-ACCEPTANCE-PLAN.md) · [Регламент IT](../operations/I11-RUNBOOK.md) · [Испытания](../uat/i11-d01/README.md).

## Подготовка

1. Сначала отдельная ВМ 2 vCPU / 4 ГБ / 40 ГБ с синтетикой. Ориентир рабочей ВМ 4 vCPU / 8 ГБ / SSD 100 ГБ / 1 Гбит/с. Проверить место под данные, WAL, временные файлы, ротацию, запас при отказе переноса и восстановление. Подтвердить UTC-синхронизацию часов. Уточнить IP, разрешённые подсети, DNS, сертификат и mount у IT. Сначала закрыть входящую сеть по умолчанию. Открывать только выбранный порт Nginx для согласованных корпоративных адресов, администрирование по правилам IT. Доступ через VPN только по решению IT. Исключить публичные адреса, NAT из интернета и обход по IPv6.
2. Установить `postgresql-16 postgresql-client-16 python3.12-venv nginx age` из одобренных источников. age нужен только для шифрования. Убрать стандартный виртуальный хост Nginx. PostgreSQL слушает только loopback, HBA ограничен нужными БД, LOGIN-ролями и локальными адресами, пароли SCRAM. Проверить `SHOW listen_addresses`, `SHOW server_version`, `pg_dump --version`, `pg_restore --version`. На этой ВМ не должно быть непривилегированных пользователей, способных обращаться к доверенному loopback-прокси.
3. Разместить утверждённый SHA в /opt/medarchive, дерево и venv под контролем IT, доступ сервисам только на чтение и исполнение. Использовать Python 3.12 и проверенный набор зависимостей. CI constraints не являются подписанным lock-файлом.

```bash
cd /opt/medarchive
python3.12 -m venv .venv
.venv/bin/python -m pip install -c constraints/ci-python312.txt -e .
.venv/bin/python -m pip check
.venv/bin/alembic heads
sudo bash scripts/install.sh
```

Установщик готовит unit-файлы, раздельные системные учётные записи и шаблоны, сохраняет заполненные файлы. Сервисы автоматически не запускает. Единственная ревизия `0077_manifest_checks`. Никаких stamp, SQLite, демонстрационных данных или восстановления исторических стендов.

## Пустая БД и доступ

Работать из корня проекта. Пример для локального DBA с peer-доступом. Обеспечить чтение SQL-файлов пользователем postgres. При конфликте имён или атрибутов остановиться.

```bash
sudo -u postgres createdb -T template0 medarchive
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d medarchive -f db/postgresql/provision-database.sql
sudo -u postgres psql -X -d medarchive
```

В psql последовательно выполнить `\password medarchive_migrator`, `\password medarchive_runtime`, `\password medarchive_backup`, `\q`. Уникальные значения хранить у IT. Скрипт отзывает права PUBLIC на БД, выдаёт CONNECT трём логинам и CREATE в public только для владельца среди проектных ролей. Только мигратор может переключиться на NOLOGIN medarchive_owner.

В изолированной операторской оболочке без записи секретов в историю, argv, журнал или Git задать через защищённый ввод только `MEDARCHIVE_MIGRATION_DATABASE_URL` мигратора. Формат URL для всех подключений проекта — `postgresql+asyncpg://LOGIN:ENCODED_PASSWORD@127.0.0.1:5432/medarchive`. Кодировать специальные символы пароля.

```bash
.venv/bin/alembic upgrade head
.venv/bin/alembic current
unset MEDARCHIVE_MIGRATION_DATABASE_URL
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d medarchive -c 'SET ROLE medarchive_owner' -f db/postgresql/grant-backup-read.sql
```

Сверить current с единственным head. До запуска приложения создать ровно одного администратора. Только для CLI подставить в `MEDARCHIVE_DATABASE_URL` временное разрешённое подключение оператора с правом начальной записи в users, выполнить `.venv/bin/medarchive-admin create-admin --username admin --full-name "Имя Фамилия"` с интерактивным сильным паролем, затем `unset MEDARCHIVE_DATABASE_URL` и закрыть доступ оператора. Не давать INSERT runtime. Проверить единственного администратора и нулевое число карт. Тестовые роли создавать только в лаборатории.

## Службы и сеть

Оба файла /etc/medarchive принадлежат root, 0600. Их читает systemd. В medarchive.env оставить production, URL только medarchive_runtime, уникальный секрет от 32 символов (например, результат `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` в приватном терминале). В backup.env вписать только URL medarchive_backup и параметры из [регламента](../operations/I11-RUNBOOK.md). Не смешивать реквизиты миграции, приложения и резервирования.

Выбрать один из двух готовых блоков server. Установить его как /etc/nginx/sites-available/medarchive, включить через ссылку в sites-enabled. Заменить 192.0.2.10 на внутренний IP ВМ во всех строках, 192.0.2.0/24 на разрешённую подсеть IT. Не менять loopback upstream. Исключить другие default_server на этом IP и порту. Не использовать глобальные real_ip_header и set_real_ip_from для доверия заголовкам клиента.

| Профиль | medarchive.env | Nginx |
|---|---|---|
| HTTPS, штатный | `MEDARCHIVE_TRANSPORT=https`, `MEDARCHIVE_COOKIE_SECURE=true` | [nginx-medarchive.conf](../../scripts/nginx-medarchive.conf), заменить archive.example.invalid на согласованное DNS-имя и указать пути к цепочке и ключу, TLS 1.2/1.3 на 443 |
| Временный HTTP по IP | `MEDARCHIVE_TRANSPORT=http`, `MEDARCHIVE_COOKIE_SECURE=false` | [nginx-medarchive-http.conf](../../scripts/nginx-medarchive-http.conf), одинаковый IP в listen и server_name, порт 80 |

Не применять development. До реальных данных ответственная служба должна подтвердить допустимость рисков D14–D18. HTTP передаёт пароль, cookie и медицинские данные открыто. При переходе настроить DNS и сертификат, закрыть HTTP, сменить секрет сессий, перезапустить приложение и проверить Secure. Оба профиля ожидают канонический Host без суффикса порта. Иной Host получает 421, клиент вне разрешённой подсети с каноническим Host получает 403. Прокси задаёт Host, X-Real-IP, X-Forwarded-For и X-Forwarded-Proto по своим параметрам и сетевому соединению, убирает Forwarded, X-Forwarded-Host и X-Forwarded-Port. Uvicorn доверяет только 127.0.0.1. Запросы с другого Origin должны отклоняться. Не протоколировать URL с параметрами, тела запросов и cookie. Проверить в том числе журналы ошибок Nginx, PostgreSQL и приложения.

1. Сначала воспроизвести [проверку двух профилей](../uat/i11-d01/README.md) в лаборатории. На ВМ проверить `sudo nginx -t`, `sudo systemd-analyze verify /etc/systemd/system/medarchive*.service /etc/systemd/system/medarchive-backup.timer`. До открытия сети провести пробную копию и восстановление.
2. По разрешению запуска выполнить `sudo systemctl enable --now postgresql medarchive nginx`, перечитать Nginx после изменения конфигурации. Сверить `ss -lntp`, с соседнего узла проверить недоступность 8000 и 5432, доверие к сертификату, вход, смену пароля, повторный вход, выход и отказ чужого Origin. В тестовой среде проверить четыре роли, пять маршрутов, HID и печать. На чистом сервере ограничиться администратором и чтением.
3. После проверки переноса и восстановления включить таймер. На тестовой ВМ проверить рестарт после аварии процесса и автозапуск после перезагрузки. Передать IT утверждённый SHA, протокол проверок и границы допуска без реквизитов.

## Площадка moodle (I11-E-FINAL)

Фактическая эксплуатационная конфигурация стенда moodle 192.168.2.92 (user-unit, Docker PostgreSQL/nginx, sshfs-хранилище, пути `i11/…`, ограничения D09/D14/D16/D18/D21–D23) и порядок обслуживания описаны в [I11-RUNBOOK.md, раздел «Площадка moodle»](../../operations/I11-RUNBOOK.md#площадка-moodle--фактическая-эксплуатация-i11-e-final-23122026). Инструкция выше остаётся целевой схемой для отдельной ВМ; на moodle применена эквивалентная схема без root.
