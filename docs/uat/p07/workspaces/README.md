# P07-07B · проверка рабочих пространств

## F16 и Q39

На 4b1f7b47ef4f83d1814bdb30f1ab7b954e4af283 оба Foundation [push](https://github.com/destorrr/medarchive/actions/runs/49848731273) и [PR](https://github.com/destorrr/medarchive/actions/runs/49848751450) остановились на высоте archive-placement. [Исторический снимок](../design-system/after/archive-placement-100.png), 1366×1574, сохранён без изменений. [Снимок после F16](f16/archive-placement-100.png), 1366×1419, взят из артефакта medarchive-q39 17023794948 второго запуска. SHA-256 8d456dbb41f0d9c1ff7ae1312a676ed2336827fb505685bc197df0fb62dc8dfb.

При сопоставлении видны причины изменения. У пустой коробки BX-1 нет зарезервированной карты. Ранее Q39 раскрывал неприменимые поля коррекции. Теперь видны обычное перемещение и снятие с полки, две ссылки печати, пакетный выбор с нулевым счётчиком. Нет ссылки истории без права. Исключительное исправление при реальном резерве проверяется отдельно в interaction_safety.py. Локальный Chromium воспроизвёл размеры нового экрана. Сравнение пяти снимков из CI с новой базой F16 прошло. Ширина 1366, допуск высоты 48 px, размытие 2 и порог средней ошибки < 4 сохранены.

## Итоговый эталон M4 и VR03

[Актуальный снимок](baseline/archive-placement-100.png), 1366×768, получен отдельным захватом Chromium из фиксированной фикстуры Q39. Экран больше не повторяет состав и управление переносом из карточки коробки. Вместо нескольких пустых секций показана одна строка об отсутствии ожидающих объектов. Пакетное перемещение, счётчик, ссылки на коробку, обе формы печати и применимые действия остались. На заполненном экране отдельно проверяются выбор и снятие выбора. В тесте сравнения только этот экран берётся из новой папки. Прежние эталоны остальных экранов и исходные ограничения не менялись.

SHA-256 актуального PNG — `4f6b7e3943aed397272d74e111069e4e9a170937b0f5a531e5f420f5777daf6b`. Повторный запуск матрицы на новой БД дал тот же файл.

## Передача на техническую проверку · 17.12.2026

[PR #16](https://github.com/destorrr/medarchive/pull/16) · код и тесты `a049e8cda071e9279f68cd7841dfc468e7368b3b` · [манифест](manifest.json) · [PNG и измерения](after/). Все десять F-ID переданы на проверку. Приёмка владельцем и независимое ревью остаются открытыми.

Ниже ссылки в первом столбце ведут к исходным сценариям и снимкам «до». Пути реализации даны от [src/medarchive](../../../../src/medarchive). Имена сценариев относятся к [tests](../../../../tests). Обозначение RW означает [remaining_workspaces.py](../../../../tests/remaining_workspaces.py), IS — [interaction_safety.py](../../../../tests/interaction_safety.py), UI — [test_postgresql_ui_browser_workspaces.py](../../../../tests/test_postgresql_ui_browser_workspaces.py).

| До | Что проверять после | Реализация | Регрессия и доказательство |
|---|---|---|---|
| [F26 P1](../../P07-FINDINGS.md#p07-f26) | Автор меняет курьера без отмены заявки. Неавтору, неактивному курьеру и после передачи отказано. Проверяются состав, аудит и снимок | routers/postgresql_archive.py, templates/postgresql_grouped_archive.html, postgresql_shipment_detail.html | routers/test_postgresql_grouped_http.py, UI test_target_qr_keyboard_registration_and_packing · [черновик](after/p07-f26-courier-changed.png) |
| [F13](../../P07-FINDINGS.md#p07-f13) | Возврат на исходную строку со страницы 2, из вкладки прав, карточки коробки, поиска карты, схемы полок, реестра ЦО или заявки | static/workspaces.js, static/lookup.js, dependencies.py, routers/postgresql_dashboard.py, ссылки data-list-back | RW admin_checks, storage_checks, request_checks и test_context_acl_and_populated_q39 · [реестр](after/admin-box-100.png), [загрузка](after/occupancy-result-100.png) |
| [F14 / M2](../../P07-FINDINGS.md#p07-f14) | Две карты подряд без повторного ввода. Обновляются доступность, состав и число в шапке. При обрыве повтор заблокирован до проверки | static/request_draft.js, templates/postgresql_grouped_central.html, routers/postgresql_archive.py | RW request_checks для двух ролей, grouped_http, UI · [выбор](after/branch-matches-100.png), [добавление](after/p07-f14-preserved-search.png), [обрыв](after/central-unknown-150.png) |
| [F15 / M1](../../P07-FINDINGS.md#p07-f15) | Поиск отдельным пунктом, возврат из исправления, доступ к истории отдельно | templates/base.html, search.html, search_fragment.html, postgresql_card_correct.html | UI test_approved_workspace_navigation, IS test_search_correction_and_access, RW · [поиск](after/branch-search-150.png), [ошибка поля](after/correction.png) |
| [F16 / M4](../../P07-FINDINGS.md#p07-f16) | Перенос из состава, отдельно полка и коррекция при резерве. Снятие доступно пустой коробке. Сервер повторно проверяет условия | templates/postgresql_storage.html, postgresql_placement.html, routers/postgresql_archive.py | IS test_directory_and_placement, UI, Q39, RW · [состав](after/filled-box-150.png), [резерв](after/placement.png), [без резерва](baseline/archive-placement-100.png) |
| [F20 / M3](../../P07-FINDINGS.md#p07-f20) | Из обоих входов одинаковый выбор коробок и курьера. Архив фиксирован. Передача отдельно. Отказ сохраняет источник и выбор | templates/components/central_dispatch.html, postgresql_central_packing.html, postgresql_central_transfer.html, routers/postgresql_central_office.py | IS test_scan_and_dispatch, RW с прямым POST от филиала · [упаковка](after/central-packing-100.png), [отправка](after/central-transfer-150.png), [ошибка](after/dispatch-transfer.png) |
| [F21](../../P07-FINDINGS.md#p07-f21) | 0 → 2 → 1 → 0, пустая команда недоступна, назначения хранятся отдельно | static/app.js, templates/postgresql_transfer.html, postgresql_placement.html | UI test_target_qr_keyboard_registration_and_packing, RW storage_checks, IS · [филиал](after/branch-assignment-application.png), [архив](after/archive-selection-100.png) |
| [F22](../../P07-FINDINGS.md#p07-f22) | Русские статусы и полномочия, неизвестное событие без исходного кода или содержимого payload | routers/postgresql_admin_pages.py, postgresql_dashboard.py, templates/admin/postgresql_user_detail.html, postgresql_audit.html | RW admin_checks, routers/test_postgresql_admin_integration.py, два теста журнала · [полномочия](after/archive-permissions-100.png) |
| [F24](../../P07-FINDINGS.md#p07-f24) | Склонения 0/1/2/5/11/21/22. Время и календарные границы Красноярска, дата рождения без сдвига | presentation.py, main.py, services/postgresql_dashboard_read.py, routers/postgresql_admin_pages.py, postgresql_archive.py, postgresql_central_office.py, postgresql_shipments.py, postgresql_transfer.py | RW test_krasnoyarsk_and_quantity, admin_checks, routers/test_postgresql_analytics.py · [дата](after/manual-intake-100.png), [аналитика](after/admin-analytics-100.png) |
| [F30](../../P07-FINDINGS.md#p07-f30) | Видны условия и сброс, различаются пустой журнал и отсутствие совпадений, 51 событие на двух страницах под одним фильтром | routers/postgresql_admin_pages.py, templates/admin/postgresql_audit.html | RW admin_checks и отказ филиалу, test_admin_audit_page_filters_and_renders_append_only_events_on_postgresql · [страница 2](after/audit-page-100.png) |

### Границы проверки

- Поиск по ФИО передаётся в теле POST. Для возврата в реестр в sessionStorage вкладки сохраняются только параметры ввода, идентификатор перехода и позиция ссылки. Ключ привязан к сеансу. Состояние применяется до 30 минут, очищается при возврате или выходе. После смены сеанса старые записи игнорируются. Назначение выбирается из фиксированного списка путей. Данные и права перечитываются. Если хранилище браузера отключено, работают обычные ссылки без гарантии восстановления клиентских фильтров.
- Время хранения и технические метки не менялись. Проверен интервал от 31.12.2025 17:00 UTC включительно до 01.01.2026 17:00 UTC исключительно. Для трёх профилей Chromium заданы Pacific/Honolulu, Asia/Tokyo и Asia/Krasnoyarsk. В Chromium вне редактирования календарные поля отображаются как ДД.ММ.ГГГГ. При фокусе работает нативный редактор с локалью браузера. Значение для отправки остаётся ISO.
- Архив использует [ручное комплектование](after/archive-manual-packing.png). В routers/test_postgresql_packing_integration.py проверены HTTP 403 для архива, область доступа и неоднозначность QR карты. В Q39 проверено отсутствие элементов сканирования на архивных страницах. [Выбор ЦО](after/scan-choice.png), [ошибка QR](after/scan-error.png) и [регистрация филиала](after/manual-intake-150.png) сохранены. Физические сканеры и принтеры не проверялись.
- Исходные [обязательные проверки](../../../../.github/workflows/postgresql.yml) остаются. Дополнительный шаг P07-07B запускает два теста административного журнала и RW на отдельной чистой базе с запретом пропусков. Артефакты GitHub Actions — medarchive-workspaces и medarchive-q39. Полная регрессия, миграции, восстановление и независимая проверка конкретного HEAD переданы в CI и ChatGPT.

### Локальные результаты

PostgreSQL 16.16, Alembic 0072_history_view, Chromium 156.0.8078.79, синтетические данные. Указаны уникальные проверки без суммирования повторных запусков.

| Набор | Прошло |
|---|---:|
| grouped_http, packing_integration, analytics, два теста admin_integration для журнала | 12 |
| test_shared_ui_components, test_q15_year и test_postgresql_dependencies | 14 |
| IS, пять браузерных тестов переходов, доступа, сканирования, справочников и неопределённого результата | 5 |
| UI, test_target_qr_keyboard_registration_and_packing и test_approved_workspace_navigation | 2 |
| q39_workspaces.py, включая пять сравнений PNG | 3 |
| remaining_workspaces.py | 2 |

Автоматически проверены [39 × 15](after/matrix.jsonl) и [15 × 15](after/populated.jsonl) конфигураций. В 810 записях нет переполнений, наложений, обрезаний или недоступных целей. Высота всех пяти эталонов совпала, максимальная средняя ошибка 1,31960 при пороге менее 4. В манифесте 50 уникальных PNG с путями и SHA-256, включая исторический и промежуточный. При разработке просмотрены сравнительные снимки размещения и уменьшенные подборки новых состояний, ошибок, форм и крайних масштабов. Полноразмерное независимое ревью и пользовательская UAT остаются за следующим этапом проверки этого PR.

## 18.12.2026 · History Q39 и кнопка очистки

На `1a82037c8b5c0c9ccddb6da2833b03248b15a627` отказ [Foundation push](https://github.com/destorrr/medarchive/actions/runs/50066391842) и [Foundation PR](https://github.com/destorrr/medarchive/actions/runs/50066400560) воспроизведён локально в tests/history_browser.py:309. При 1024×600 и 150 % область просмотра равна 683×400 CSS-пикселям. После сброса прокрутки центр кнопки находился в точке (608,33; 424,03), поэтому elementFromPoint возвращал null. После вертикальной прокрутки на 224 CSS-пикселя центр оказался на Y = 200,03. В него попадает элемент path внутри кнопки. Размер 40×40 и зазор до поля 8 CSS-пикселей сохраняются.

[До прокрутки](history-clear/search-clear-before.png) · [после прокрутки](history-clear/search-clear-after.png) · [15 измерений поиска и SHA-256](history-clear/geometry.json). Оба снимка окна Chromium просмотрены. Полная матрица записывается в q39.json артефакта medarchive-history. При отказе дополнительно сохраняются search-clear-failure.json и PNG. Журнал содержит границы поля и кнопки, масштаб, прокрутку, координаты центра, найденный элемент и отдельные признаки доступности.

Тест проверяет геометрию в обеих позициях. Если центр изначально в видимой области, перекрытие уже там приводит к отказу. После прокрутки требуется видимость всей кнопки, точное попадание и отсутствие горизонтального сдвига. Сохранены общий контроль перекрытий и проверка фокуса. Дополнительно проверены Tab, Enter, очистка и возврат фокуса. Отрицательные примеры включают перекрытие фиксированным слоем, размер 39 px по каждой оси, наложение на поле и скрытие кнопки. Изменений приложения, эталонов и порогов в этом исправлении нет.

Выполнены локально шаг истории и все последующие наборы Foundation на синтетических данных. Для каждого набора использована изолированная база PostgreSQL 16.16 с 0072_history_view, без пропусков тестов.

| Набор | Прошло |
|---|---:|
| history_contract.py и history_browser.py, 22 состояния × 15 конфигураций | 11 |
| Два теста журнала и remaining_workspaces.py, 225 измерений | 4 |
| printing.py, A4 | 2 |
| interaction_safety.py | 6 |
| q39_workspaces.py, 585 измерений и пять сравнений | 3 |
| test_postgresql_ui_browser_workspaces.py | 6 |

Всего 32 теста и 1140 измерений. Отдельно прошли scripts/local_uat.py --check в Docker с восстановлением 0072 и проверка scripts/backup.sh на изолированной базе 0024i. Для последней использованы локальные клиенты PG16, age, порт 55372 и отдельные имена баз. Подтверждены отказ при наличии незашифрованной копии, ротация до 24 архивов, права 0600, расшифровка и pg_restore с проверкой таблиц. Публикацию артефактов и полный прогон на GitHub проверять для нового HEAD.
