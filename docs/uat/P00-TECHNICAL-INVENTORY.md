# UAT-P00 · Техническая инвентаризация МедАрхива

13.12.2026 · `destorrr/medarchive` · `feature/uat-p00-inventory` от `feature/uat-refinement`

**Исходный SHA** `78d4b5e5b9f18f58bf13a4ef22c6273fcd1909ba` (GitHub, `git ls-remote`, локальный родитель).

**Результат.** Статическая часть P00 подготовлена. Переход к изменению схемы пока не подтверждён. Главные зависимости — регистрация без коробки, проверка членства через цикл даже в транспортных триггерах, три запрета коробочной выдачи в 0005, поштучная приёмка P09 и разные источники факта получения. Ни один пакет P01–P06 здесь не реализован.

Основания — [план, редакция 13.12](IMPLEMENTATION-PLAN.md), [решения](DECISION-REGISTER.md), [приёмка](ACCEPTANCE-CHECKLIST.md), [предварительная сверка](TECHNICAL-REVIEW.md). D-043 утверждает план. Для ключа действует D-041 вместо D-008 и уточняет D-024/033/026, для смешанных коробок D-037 уточняет D-011/023, для всех получателей действуют D-031 и D-042. Закрытые вопросы не переоткрываются.

- **Факты** ниже установлены по коду, графу ревизий, тестовым сценариям и метаданным GitHub. SQL описывает ожидаемый эффект `upgrade`. Каталог работающей БД не снимался.
- **Предложения** в колонках «Изменение» и в плане проверок описывают будущую реализацию. Имена новых полей, вид снимка и способ переноса FK ещё предстоит проверить.
- **Не проверено** наличие и качество записей, фактическое исполнение команд и прав на PostgreSQL. [Backlog](../ux-audit/IMPLEMENTATION-BACKLOG.md) B00-1/B02-1 фиксирует отсутствие развёртывания на дату прежней проверки. Это не основание объявить любую обновляемую БД пустой.

Пути Python и шаблонов далее от `src/medarchive/`, номера ревизий — префиксы файлов в `migrations/versions/`. Индексы в конце показывают прямые ссылки в коде и тестах. Ниже разобраны также косвенные вызовы, SQL в строках и данные, переданные в шаблоны под другими именами.

## 1. Карта реализации

### P01 · Карта, точный ключ и регистрация (COM-001/002/003)

| Узел и подтверждённый контракт | Изменение |
|---|---|
| `adapters/postgresql/models.py` — `Card.id` UUID, `card_number` уникален отдельно, `full_name`, `date_of_birth`, `origin_branch_id` обязательны. Года услуг нет. В 0001 есть FK на branches и индекс полнотекстового поиска ФИО. | После проверки данных ввести обязательный год и UNIQUE по номеру, полному ФИО, дате рождения, году услуг и филиалу происхождения. Сохранить контроль конфликтов на всех этапах перехода. Заменить одиночную уникальность в БД и ORM в согласованном переключении. Оставить UUID во всех FK, индекс поиска проверить отдельно. Телефон вне ключа. |
| `adapters/postgresql/repositories.py` — `CardRepository.get_by_id/get_by_number/search/create`. Одиночный поиск по номеру через scalar_one_or_none, ILIKE по номеру/ФИО, непосредственное создание ORM. Вызовов карточного `get_by_number` в приложении поиском не найдено. | Оставить UUID, заменить одиночный lookup точным ключом либо списком доступных кандидатов, сортировать с UUID при равенстве. Прямое создание не предоставлять runtime. |
| `services/postgresql_card_intake.py` — `parse_payload` (JSON v1, `birth_date` → `date_of_birth`), `inspect_from_qr`, `register_from_qr`, `register_manual`, `_protected_registration`, старый `_create_card`. В 0031 advisory lock и SELECT только по номеру, manual возвращает duplicate, QR сравнивает имя и дату после lookup. | Сохранить QR МИС. Блокировать коробку и проверять активного сотрудника, подразделение, баланс, статус, custody, резерв, списание и транспорт в команде. Год брать из первоначальной коробки, филиал из контекста сотрудника. Использовать все пять полей при поиске и разрешении гонки. При точном совпадении на чужом балансе запретить создание и добавление, показать только допустимые сведения о месте. |
| `routers/postgresql_packing.py` — `scan_card` (также POST `/packing/confirm-card`) и `manual_card` вызывают регистрацию и добавление до общего commit. Ключ регистрации выводится через uuid5 с box_id, но сама SQL-регистрация коробку не получает. `_render_packing` фильтрует баланс, доступность, членство и манифест, без origin. | Объединить защищённую регистрацию с добавлением в одну неделимую операцию вместе с P02. Повтор в той же коробке не добавляет запись. Проверить `packing_lookup` и `add_existing_card` по UUID, для отправки в архив требовать одновременно свой origin и текущий баланс. Повторять проверки при записи, включая подменённый POST. |
| `main.py:create_app` подключает роутер. GET `/cards/register` → `registration_page`, POST `/cards/register/qr` и `/cards/register/manual` → `register_qr/register_manual` с `branch_only` и собственным commit без коробки. Ссылки есть в `_packing_context`, `routers/postgresql_dashboard.py:_dashboard_context`, `templates/base.html` и `components/workspace_actions.html`. | Вывести отдельную регистрацию и `_render_registration` с формой из рабочего потока. Закрыть оба прямых POST, прежнюю SQL-сигнатуру и резервный путь записи. Проверить отсутствие побочных эффектов даже по прямому URL. |
| `services/postgresql_card_correction.py` — `_authorized_card/inspect/correct`, `routers/postgresql_dashboard.py:card_correct_page/card_correct_action`. 0029 сворачивает пробелы, меняет ФИО и дату с причиной. Подсказки manual используют casefold, ё→е и свёртку пробелов, SQL-подсказка 0031 использует lower. | Проверить коллизию полного ключа при исправлении. Разделить точное сравнение сохранённых значений и подсказки. Проверить пробелы, регистр, ё/е на одинаковых входах в Python и SQL. Не расширять эквивалентность автоматически. Новая физическая карта после смены фамилии получает свой UUID, старая ищется по прежней фамилии. |

### P02 · Коробки и состав (COM-001/002/004, AR-002, BR-001)

| Узел и подтверждённый контракт | Изменение |
|---|---|
| `adapters/postgresql/models.py` — `Box` хранит текущие указатели и создателя, `BoxCycle` связывает номер цикла с коробкой, `BoxCardMembership.box_cycle_id` обязателен. Активность обычно определяется через `ended_at IS NULL` и `removed_at IS NULL`. | Зафиксировать место создания и режим комплектования, год первоначальной коробки. Вариант после preflight — прямой FK членства на Box с сохранением прежних UUID членства и ссылок на исторические циклы. Для старых строк проверять согласованность двух связей, для новых требовать прямую без создания цикла. Не размножать членства при переносе. |
| `services/postgresql_shipment_workflow.py` — `_protected_pack/create_box/add_card_to_box/remove_card_from_box/_active_membership/repack_archive_cards/write_off_box`. 0032 открывает цикл даже при создании, закрывает при опустошении, создаёт следующий при добавлении. 0037 содержит вторую реализацию упаковки. | Менять обе реализации, не открывать новые циклы. Пустая коробка остаётся активной до явного списания. Сохранить уникальную нумерацию и запрет восстановления. Добавить обычное изменение года пустой коробки и отдельную атомарную корректировку года наполненной до передачи с `card_correct`, проверкой подразделения, причины, конфликтов внутри набора и с остальными картами, историей до/после. |
| `services/postgresql_archive_workflow.py` — `_protected_storage/place_box/move_box/batch_place_boxes/remove_box_from_shelf/correct_placement`. `services/postgresql_reservations.py:box_has_grouped_reservation` блокирует карты по UUID через цикл. 0040/0046 проверяют открытый цикл при снятии с полки. | Использовать фактический состав, сохранить блокировки, проверки полки, размещения и резервов. Обновить также извлечение и возврат в заявке, подготовку черновика и транспортные указатели уже при переключении членства. Не активировать индивидуальное размещение. |
| `routers/postgresql_packing.py:create_box/remove_card/write_off_box`, `routers/postgresql_archive.py:placement_page/create_internal_box/archive_add_card_to_internal_box/archive_remove_card_from_internal_box/repack_archive_cards/archive_write_off_box`, `routers/postgresql_central_office.py:central_packing_page/central_create_box/central_add_card/central_remove_card/central_write_off_box`. | Проверять одногодичность первоначальной коробки. При переупаковке в архиве, ЦО и для филиал→ЦО сохранить год и origin карт. Смешанная коробка без года и диапазона. Пересчитать состав, доступность, блокировки и итоги во всех трёх ролях. |
| `routers/postgresql_box_labels.py:box_label_page/_box_qr_data` проверяет доступ по текущему месту, QR содержит UUID коробки. `routers/postgresql_dashboard.py:admin_box_cycle_detail` читает членства, авторов и события по идентификатору цикла. | Разделить право чтения по текущему месту и реквизиты места создания. Оставить историческое чтение циклов, в текущем составе их не требовать. Для P05 предоставить актуальный состав и происхождение, сохранить неперсональный QR и независимость печати от комплектования. |

### P03 · Маршруты, манифест и приёмка (AR-001, BR-001)

**Факты.** `domain/transport_responsibility.py:classify_transport_route` различает ordinary_box и p09_card. `domain/transport_manifest.py:Manifest/ManifestCard/validate_manifest` требует либо только коробки, либо только карты с полным набором готовых позиций. `receipt_progress` вычисляет прогресс по переданным меткам. `services/postgresql_manifest.py:manifest_cards` сначала возвращает строки ShipmentCard, при их отсутствии для черновика читает активный состав, после передачи строит словарь по событиям `card.shipment_handed_over` с shipment_id и box_id. Пустой результат или повтор ключа в словаре не доказывают полноту истории.

| Разрешённый маршрут | Связь с заявкой и точки изменения |
|---|---|
| Филиал → архив | Без заявки. `routers/postgresql_transfer.py:_transfer_context/create_draft_batch/confirm_transfer/finish_draft/edit_draft`, фильтр архива и два серверных сравнения target.kind. Добавить проверку origin и баланса для этого назначения. |
| ЦО → архив | Возврат без заявки. `routers/postgresql_central_office.py:central_transfer_page/central_transfer_confirm/central_draft_action`. Сохранить запрет внешнего хранения в грузе. |
| Архив → ЦО | Заявка ЦО. Перевести `grouped_archive_action` и `grouped_receive_page` с отдельных карт на коробки с позициями. |
| Архив → филиал | Заявка своего подразделения. `routers/postgresql_branch.py:branch_receive_page` сейчас выбирает in_transit по месту назначения и читает ShipmentCard. Нужны привязка получателя, коробки и частичный прогресс. |
| Филиал → ЦО | Самостоятельная отправка после проверки вне системы. Расширить выбор цели и серверные проверки филиала. Входящий список ЦО сейчас делает внутренний JOIN на archive_requests и потеряет отправление без заявки. Не изменять завершённую заявку филиала. |

**Предложение.** Один и тот же разрешённый набор проверять в классификаторе, командах и триггерах, включая создание и редактирование черновика. Исключить ЦО→филиал и остальные комбинации. Все пять маршрутов требуют зарегистрированных непустых коробок при передаче. Сохранить бумажный реестр без программной проверки печати.

1. В `services/postgresql_shipment_workflow.py` проверить `_protected_draft/create_draft/create_box_drafts/edit_box_draft/cancel_draft/add_box`, `_protected_transport/hand_over` и параллельный P09 handover. Закрыть `add_standalone_card` для новых отправок. Под блокировками сверить полный состав с черновиком и сохранить неизменяемые пары box UUID → card UUID с shipment UUID и, для выдачи, item UUID. Возможен отдельный снимок с FK на shipment_boxes и уникальностью (shipment_id, card_id). Исторические форматы читать по их собственным фактам. Исключить двойной учёт снимка и ShipmentCard.
2. В `routers/postgresql_archive.py:receive_page/receive_box/receive_confirm/record_discrepancy/resolve_discrepancy` и двух других ролях ввести по одной коробке ожидаемое количество из снимка, фактическое от сотрудника и отметку о выявленном несовпадении состава. При расхождении записать попытку, исполнителя, время, оба количества и вид расхождения. Вернуть сохраняемый результат без приёмки. Текущий rollback на ValueError может стереть попытку. Отличать повтор command_id от нового пересчёта.
3. В `receive_box/receive/_complete_box_shipment` и `_protected_discrepancy/record_box_discrepancy/resolve_box_discrepancy/correct_box_receipt/reconfirm_box_receipt` сохранить missing/extra отдельно. До фактического устранения вне программы не принимать проблемную коробку, даже при равном количестве. Новая проверка не стирает первую. Остальные коробки независимы. Не изменять манифест, не принимать часть содержимого, не размещать автоматически.
4. Закрыть обходы через POST `/receive/confirm`, `/branch/receive/confirm`, старые `receive_resolve/branch_receive_resolve/central_receive_resolve`, `resolve_exception/_receive`, массовый SQL receive и reconfirm без проверки. `central_receive_page` при `_grouped_enabled` делегирует grouped-экрану, старый `central_receive_confirm` возвращает 409. `services/postgresql_receive_queries.py:exception_shipments` и `_incoming_shipments` читают прежний формат. Не возвращать исключённый статус exception.
5. Согласовать `routers/postgresql_shipments.py:shipment_detail/correct_receipt/reconfirm_receipt`, `domain/receipt_correction.py` и `adapters/postgresql/receipt_correction.py:resolve_ordinary_box_receipt_correction/project_effective_box_receipt` с эффективным получением. Сохранить действующие полномочия коррекции. Не выдавать их автоматически всем получателям.

**Ответственность.** `resolve_transport_responsibility` применяет эффективное получение конкретного объекта. `services/postgresql_responsibility.py:current_responsibilities` читает для Card/Box пару current_location_id/current_shipment_id, курьера и снимок имени из shipment.handed_over. Вызывается для карт в `_search_context` и `central_custody_page` после ограничения видимости. Черновик оставляет ответственность отправителю, передача переводит её курьеру, фактически принятая коробка и все её карты переходят получателю. Внешнее хранение оставляет баланс ЦО.

**Риск коррекции.** В 0045 correct добавляет аннулирование и может переоткрыть отправление, но не перемещает объекты обратно и не стирает исходное received_at. Reconfirm проверяет расположение у получателя. Простое чтение указателей либо первой метки недостаточно для проверки исправленного случая. Проверить согласованность эффективной приёмки, ответственности, размещений, последующих перемещений и уже закрытых позиций. Не моделировать физическое перемещение задним числом. Любое фактическое противоречие, требующее нового правила, блокирует только соответствующий переход.

### P04 · Единая заявка и резерв (BR-001, COM-003, AR-001)

| Факт | Изменение совместно с P03 |
|---|---|
| `routers/postgresql_archive.py:_grouped_enabled` проверяет наличие `grouped_fulfillment_courier_snapshot`. `grouped_requests_page/grouped_central_action` требуют central_only. Список допускает чужие отправленные заявки по статусу, а черновик фильтрует по requested_by. `grouped_archive_page/grouped_archive_action` обслуживают архив. | Сохранить единую модель. Зафиксировать подразделение-заявителя отдельно от автора. Ограничить списки, прямое открытие UUID, поиск, историю, действия и replay подразделением, сохранить авторство черновика и полномочия архива. Проверять активность подразделений и origin филиала для каждой позиции. ЦО доступно происхождение всех филиалов. Не расширять общий доступ снятием Depends. |
| `services/postgresql_grouped_requests.py:_actor/_draft/_replace_items/_protected_draft/create_draft/edit_draft/submit`. 0036 создаёт активный резерв уже в черновике. `services/postgresql_reservations.py:has_grouped_reservation/box_has_grouped_reservation/has_writeoff_request`. | Сохранить общий уникальный резерв по card UUID без приоритета. Под блокировками проверять архивный баланс и конфликты с транспортом, внешним хранением, списанием и другими заявками. Пропускать только собственный резерв проверенной операции исполнения. Различать автора исключения и исторический статус removed_by_central_office. |
| `_protected_process/start_processing/_processing_item/remove_item/restore_item/mark_not_found/complete_empty/cancel` зависят от истории извлечения и возврата. Старый `_finish_if_no_extracted` не является эталоном после 0062. | Сохранить полную обработку, отсутствие выдачи завершать явной командой complete_empty без фиктивной отправки. Проверить исключение, восстановление, отмену и возврат в доступную коробку с сохранением source_membership_id/returned_membership_id. В grouped_archive_page сейчас используется coalesce(original.box_cycle_id, m.box_cycle_id) и выбирается полка на момент извлечения. Сохранить это историческое значение отдельно от коробки выдачи. |
| `_protected_fulfill/create_fulfillment_draft/_fulfillment_draft/change_fulfillment_courier/handover` и 0038 работают с ShipmentCard без коробок. `confirm_item_receipt` делегирует `confirm_bulk_receipt`. POST `/central/receive/grouped/confirm` → `routers/postgresql_central_office.py:grouped_receive_confirm` принимает список item_ids. | Установить связь заявка → отправление → коробка → (позиция, карта). Множество пар (item UUID, card UUID) во всех коробках должно в точности равняться готовому набору extracted, без лишних, пропусков и дублей. Проверять при формировании и повторно при передаче. Не отправлять до обработки остальных. Убрать индивидуальный и массовый приём позиций из всех точек входа. |
| 0038 переводит позиции в issued_pending_receipt, затем completed. 0018 связывает reservation_active с состоянием родителя. | По эффективной приёмке коробки атомарно подтвердить все её позиции, обновить ответственность, прогресс и события. Завершить родителя только при конечном результате всех позиций и получении всех выданных. Проверить сохранение резервов до соответствующего перехода, освобождение при завершении/отмене и отсутствие повторного завершения при replay. |

**Порядок переключения.** P01 и P02 проверять вместе до включения обязательного года. Потребители членства из P03/P04 должны уже работать с новым FK либо через совместимое чтение. Затем P03 и P04 переключать вместе с guard-функциями, HTTP и запретом старых команд. Между этими этапами нельзя оставлять рабочую ветку с несовместимыми читателями или доступным обходом. В P05 остаются оформление и две формы A4, в P06 — итоговая регрессия и UAT.

## 2. Чтение, история, шаблоны и JavaScript

| Фактический потребитель | Что проверить при смене контракта |
|---|---|
| `routers/postgresql_dashboard.py:postgresql_dashboard/target_role_home/_search_context/_highlight_patient_name/postgresql_search_page/postgresql_search_results/postgresql_search_submit`. `templates/dashboard.html`, `postgresql_role_home.html`, `search.html`, `search_fragment.html`. | В _search_context действуют префиксы частей ФИО, точный номер при object_search и видимость по балансу либо маршруту в пути. Сохранить способы поиска, подсветку, HTMX и scope. Различать одноимённые карты по UUID, году и происхождению во всех электронных списках. Филиал происхождения не заменяет фильтр права чтения. Не открывать дополнительные персональные поля. |
| `_admin_objects/admin_box_cycle_detail/postgresql_history_page/object_history` того же роутера, `routers/postgresql_admin_pages.py:incident_detail_page/card_restore_page/admin_audit_page`. `templates/admin/postgresql_{objects,objects_rows,box_cycle,incident_detail,card_restore,audit}.html`, `postgresql_{history,object_history,card_correct,writeoff}.html`. | В postgresql_history_page филиал видит историю карт по origin, а visible_requests опирается на card_id и fulfillment_shipment_id родителя, которые 0025 требует оставить NULL. Перейти на связь с позициями и подразделением без расширения видимости. Обновить позиционные строки SQL и состав, подписи карт, события и scope. Сохранить просмотр прежних циклов и связанных карточных UUID, различать ФИО сотрудника и пациента. Не приписывать старым событиям текущий состав. Исторический экран инцидента читает ShipmentCard. |
| `services/postgresql_dashboard_read.py:storage_rows/storage_detail`, `routers/postgresql_dashboard.py:analytics_storage_v5/storage_page`. `templates/analytics_storage_v5.html`, `postgresql_{storage,placement}.html`. | Перенести count, поиск по номеру/ФИО, фильтры, карточки полки и repack с открытого цикла на активное членство. Отдельно оставить историю добавлений/извлечений. Проверить встроенный fetch и повторное отображение результатов. |
| `services/postgresql_dashboard_read.py:queue_summary/QUEUE_SQL/queue_detail/movement_series/analytics_allowed`, `analytics_page`, `templates/postgresql_analytics.html`. | Сейчас фильтры all/branch_archive/co_archive, поступление в архив по shipment_boxes.received_at, выдача из архива и получение ЦО по shipment_cards с request_item_id и времени передачи/получения. В QUEUE_SQL для requests жёстко указан источник «Центральный офис». Сверить очереди с детализацией, маршруты и подписи с фактическим получателем. Считать один раз коробку либо позицию в соответствующей метрике, учитывать аннулирование и повтор без удвоения. Сохранить UTC и dashboard_view. |
| `routers/postgresql_shipments.py:_visibility/_manifest/_courier_names_at_assignment/shipment_list/shipment_detail`, `_transfer_context`, `receive_page`. `templates/components/shipment_register.html`, `postgresql_{transfer,central_transfer,shipments,shipment_detail,receive,receive_detail,branch_receive,central_receive}.html`. | Сверить ограничения направления, снимок имени курьера, число карт по коробкам, прогресс, корректировки и доступ по URL. Сейчас _manifest и архивное чтение используют первичный received_at. Проверить формы receive/confirm и reconfirm, назначения курьеров в JS и скрытые command_id. Сохранить отображение исторических отдельных карт. |
| `templates/postgresql_{card_intake,packing,central_packing,central_custody,box_label}.html`, `components/branch_lookup.html`. | Встроенный JS филиала обрабатывает Enter и формы. В `postgresql_central_packing.html:38` JSON.parse извлекает только card_number, затем matches.find и requestSubmit отправляют первый результат. Заменить выбором доступного UUID при неоднозначности с годом, происхождением и местом, включая аналогичное требование для архива. Перепроверять сервером. Внешнее хранение использует data-атрибуты, выбор и возврат карт. |
| `templates/postgresql_{grouped_central,grouped_archive,grouped_receive,central_requests,requests}.html`. `static/co-v11.js`, `static/archive-v14.js`, `static/app.js`, `templates/base.html`. | В grouped_receive форма co-receipt и JS считают отмеченные item_ids. Перевести на факт по коробке. Проверить переключатель поиска, историю и archivePrintRequest отдельно от будущего реестра коробки. Сохранить общие подтверждения форм и клавиатурную навигацию. Код HTMX не определяет ключ карты. Старые одиночные заявки не возвращать. |

**Граница поиска.** В `domain/models.py` и `repositories/base.py` остались прежние типы с int и Box.origin_branch_id. Они не доказывают наличия такого поля в PostgreSQL Box. В `templates/packing_fragment.html`, `request_new_results.html`, `receive_return_result.html`, `admin/incidents.html`, `admin/users.html` есть прежние ссылки. Не подключать эти формы. В `cli.py:main/create_first_admin`, UserRepository, администрировании пользователей и курьеров (`templates/admin/postgresql_{users,user_detail,couriers}.html`) full_name не является ключом карты. Отдельного рабочего импортёра карт в `src/` и `scripts/` не найдено. Проверены QR, ручной ввод, утилиты сверки и тестовый SQL. `scripts/check-i01-results.py` и `check-i02-results.py` проверяют состав результатов тестов, а не груз.

## 3. Alembic и защищённые SQL-контракты

### Цепочка и переопределения

**Факты.** `alembic heads` и `alembic history` дали одну линейную цепочку из 76 ревизий от `0001_initial` до `0067_system_units`. Порядок задаётся down_revision. Файл `0007_external_organization_custody.py` имеет revision `0009_external_org_custody` после 0008. Между 0024 и 0025 идут 0024a–i. `db/postgresql/001_initial_schema.sql` — снимок, 0001 содержит собственный SCHEMA_SQL. Не изменять старые ревизии и импортируемый ими код. Путь 0025 блокирует входные таблицы и требует успешной сверки E3 и пустой истории заявок. Его нельзя повторно применять как преобразователь схемы 0067.

| Ревизия | Что учитывать в новых миграциях после 0067 |
|---|---|
| 0002–0010, 0024g/h/i | 0024g меняет старые проверки манифеста и указателя до их замены в 0025. 0024h разрешает размещение активной пустой коробки. 0024i заменяет guard_box_membership_mutation, сохраняет историю, проверяет отправку и размещение через цикл. 0005 содержит отдельные запреты, перечисленные ниже. |
| 0012–0024 | Позиции, FK заявки и получения, расхождения, валидаторы и история. 0016 содержит собственные тела validate_target_manifest/receipts. Сопоставить с `adapters/postgresql/target_manifest_sql.py:TARGET_MANIFEST_SQL` и `target_receipt_sql.py:TARGET_RECEIPT_SQL`. Изменение этих констант само по себе установленную схему не обновит. 0020 переводит два триггерных обработчика 0019 в SECURITY DEFINER. |
| **0025_workflow_cutover** | Вызывает `adapters/postgresql/target_grouped_cutover.py:install_grouped_request_constraints_sync/_install_grouped_constraints` → `target_ordinary_cutover.py:install_ordinary_manifest_constraints_sync(include_p09=True)` → `target_transport_cutover.py:install_transport_constraints_sync`. Заменяет прежние consistency, received_manifest, draft_only и previous_shipment_pointer/current_shipment_status. Удаляет fk_card_shipment_manifest, оставляет проверку коробочного FK и отложенные указатели. Меняет guard_shipment_update через pg_get_functiondef. Создаёт grouped_fulfillment_courier_snapshot. Имена rehearsal в этих триггерах относятся к установленному пути. |
| 0026–0044 → **0045_effective_receipt** | 0026 добавляет списание карты, далее устанавливаются защищённые команды. 0045 патчит guard_shipment_update и guard_transition_metadata, заменяет guard_receipt_invalidation, shipment_transport (0034) и shipment_discrepancy (0035). Сохранять correction_of_event_id, box_receipt_invalidations, shipment.reopened и повторное подтверждение. |
| 0046–0057 | 0046 меняет set_permission и добавляет correct_placement. 0047 блокирует запись индивидуальных размещений. 0048 заменяет writeoff. 0049 создаёт command_ledger и box_writeoff, 0050–0057 добавляют обёртки и меняют EXECUTE. |
| **0058_runtime_acl**, 0059, 0060 | Граница прав ниже. 0059 оборачивает credential. 0060 через pg_get_functiondef заменяет генератор номера внутри pack 0032 на BX- с medarchive_box_number_seq. Не возвращать случайную нумерацию. |
| **0061_missing_box_receipt** | В телах после 0045 удаляет требование уже принятой коробки для снятия missing и добавляет запрет приёмки выбранных коробок при открытой missing. Обёртка 0053 при этом не заменяется. |
| **0062_grouped_complete_empty** | Патчит grouped_process 0037 и grouped_process_command 0051. Убирает автоматическое закрытие и добавляет явное complete_empty при отсутствии выдаваемых позиций и наличии not_found либо removed_by_archive. |
| 0063, **0064_discrepancy_closure** | 0063 заполняет request_number, выполняет SET CONSTRAINTS ALL IMMEDIATE перед DDL, устанавливает положительный уникальный identity. 0064 заменяет rehearsal_discrepancy и rehearsal_discrepancy_closure, дополнительно патчит shipment_discrepancy после 0061 для обязательного существующего observed box. Для missing при закрытии важно эффективное получение с момента отметки, для extra — событие разрешения. |
| 0065–0067 | Три последовательные версии directory, секции, trg_shelf_section_guard, строгая привязка полки, trg_active_system_unit_user. В 0067 деактивация системной единицы проверяет незавершённые заявки, у филиала сверить новую зависимость от заявок своего подразделения. В 0065–0067 новых тел shipment_transport/grouped_process нет. |

### Поверхность команд

Имена в таблице имеют префикс `public.medarchive_`. Левая часть — вызываемая граница с ledger, справа — внутреннее тело. Для каждой смены сигнатуры одновременно проверить SQL-вызов и `to_regprocedure` в сервисах, старые перегрузки, grants и проверки replay. Старое тело без обёртки не должно стать доступным при отсутствии новой функции.

| Пакет | Команды и исходные ревизии | Изменение или регрессия |
|---|---|---|
| P01 | `register_card_command` (0056) → `register_card` (0031), `correct_card_command` (0056) → `correct_card` (0029) | Сейчас регистрация принимает actor, number, name, birth, phone, source, confirmed, command, correlation. Добавить проверенный контекст коробки и единый результат регистрации с упаковкой. Согласовать обработку коллизий при изменении имени/даты. |
| P02 | `pack_command` (0054) → `pack` (0032+0060), `repack_command` (0055) → pack, `box_writeoff` (0049, самостоятельная) | create/add/remove, блокировки, история, списание без нового цикла. Создание с массивом карт проверять наравне с add. Нужна защищённая операция исправления года с ledger. |
| P02 | `storage_command` (0054) → `storage` (0040), `correct_placement_command` (0055) → `correct_placement` (0046) | Изменить чтение членства, проверку пустоты и резерва. Проверить place/move/remove, причину корректировки и rollback пакета. |
| P02–04 | `external_custody_command` → `external_custody` (0030), `writeoff_command` → `writeoff` (0041→0048), обе обёртки 0056 | Сохранить запреты для карт в коробке, грузе, резерве и конфликтующих операциях. Проверить `services/postgresql_card_custody.py` и `postgresql_card_writeoff.py`, включая restore. Адаптировать проверки доступности к новому манифесту. |
| P02–03 | `shipment_draft_command` (0053) → `shipment_draft` (0033) | create/add/edit/cancel, маршрут, автор, доступность непустого состава, конфликт с резервом и размещением. |
| P03–04 | `shipment_transport_command` (0053) → `shipment_transport` (0034→0045+0061), `shipment_discrepancy_command` (0053) → `shipment_discrepancy` (0035→0045+0061+0064) | Вход transport сейчас actor/action/ship/box/command/correlation без количества. Проверить handover, receive_box, receive, record/resolve/correct/reconfirm. В replay 0053 есть фильтр request_id IS NULL. Обеспечить количественный контракт и для заявок с собственным scope. |
| P04 | `grouped_draft_command` (0050) → `grouped_draft` (0036), `grouped_process_command` (0051+0062) → `grouped_process` (0037+0062) → внутренний `grouped_pack` (0037) | Зафиксировать заявителя, origin, резерв и полный набор. Обновить отдельные проверки роли и replay. Не выдавать EXECUTE на grouped_pack. |
| P03–04 | `grouped_fulfill_command` (0052) → `grouped_fulfill` (0038), `grouped_cancel_command` (0052) → `grouped_cancel` (0039) | Вместо receive с p_items uuid[] принимать коробку с проверкой состава и количества. Учитывать собственный резерв при комплектовании. Сохранить смену курьера, snapshot, причины отмены, p_boxes и возврат карт по членствам. |
| Смежные | `directory_command` (0057) → `directory` (0042→0065→0066→0067), `set_permission_command` → `set_permission` (0028→0046) | Регрессия активных подразделений, филиалов, полок и действующих разрешений. Не вводить роли и не менять модель полномочий. |

### Ограничения, триггеры и права

**Факты и точки адаптации.** У функций ниже тот же префикс. В шаблонах имён триггеров `{table}` означает таблицу из цикла установщика.

- **P01–02.** Найти фактическое имя UNIQUE(card_number) через pg_constraint. Сохранить `uq_card_one_active_box` (card_id при removed_at IS NULL), `ck_box_membership_dates`, `uq_box_one_open_cycle`, `ck_box_cycle_dates`, уникальность (box_id, cycle_number) и box_number. Индекс `ix_box_memberships_cycle` оставить для истории, для прямого FK проверить индекс активного состава. Перевести `trg_box_membership_mutation_guard` (0024i) и отложенные `trg_{table}_box_card_consistency` → `assert_box_card_consistency` (0002, cards/boxes/box_card_memberships/box_cycles) с JOIN через цикл. Иначе новые строки могут выпасть из проверок. Сохранить `trg_box_cycle_history_guard`, запреты удаления и проверки внешнего хранения.
- **P02–03.** Проверить `uq_box_one_active_placement`, `trg_archive_placement_guard`, `trg_box_leaving_shelf_guard`, `trg_shipment_box_not_placed`, `trg_shipment_card_not_placed`, `trg_box_membership_card_not_placed`, `trg_box_placement_cards_not_placed` (0002/0003/0024h), `trg_retired_card_placement` (0047). Проверить блокировку состава при draft, в пути и при частичном получении. Замена циклов затрагивает также `target_transport_object` из 0023 и `rehearsal_validate_ordinary` из 0025.
- **P03–04, блокирующие проверки 0005.** `trg_shipment_card_custody_and_archive_box_guard` → `guard_card_external_custody` запрещает box_id у карт архив→ЦО, `trg_shipment_box_archive_issue_guard` → `guard_archive_box_issue` запрещает саму коробку, `trg_archive_central_route_manifest_guard` → `guard_archive_central_route_manifest` проверяет изменение концов маршрута. В последующих upgrade их снятия не найдено. Заменить устаревшие условия во всех трёх, сохранить запреты для внешнего хранения (`trg_card_external_custody_update`, `trg_external_card_box_membership_guard`).
- **P03.** `trg_rehearsal_route_guard`, `trg_shipment_route_immutable`, `trg_shipment_transition_metadata_immutable`, `shipments_status_check` (partially_received сейчас требует request_id), `ck_shipment_distinct_locations`, `ck_shipment_handover_time`, `ck_shipment_received_fields`, `ck_shipment_cancelled_fields`, `ck_target_no_incident_metadata`. Обычная частичная приёмка сейчас сохраняет in_transit. Проверять прогресс по коробкам, не переносить статус P09 механически.
- **P03.** Для cards и boxes сохранить `ck_card_exactly_one_location`, `ck_box_exactly_one_location`, FK current_shipment, `fk_box_shipment_manifest`, `trg_{table}_movement_guard`, `trg_{table}_transit_insert_guard` (0008). Перепроверить `trg_{table}_target_transport_pointer` → `guard_target_transport_pointer` → `target_transport_object`, который сейчас различает членство в коробке и отдельную позицию P09 по первой метке receipt. Проверять факты по каждой коробке и карте.
- **P03–04.** `trg_{table}_rehearsal_mutation` на shipment_boxes/cards и отложенные `trg_{table}_rehearsal_manifest` ещё на shipments/cards/boxes. Сохранить запрет изменения груза после передачи. Согласовать валидаторы 0016, `trg_p09_manifest_consistency` → `check_p09_manifest_deferred` (0021), `trg_fulfillment_link_history`, `trg_object_receipt_history` (0022), `fk_shipment_card_containing_box`, `uq_shipments_request_id`, `uq_shipment_cards_request_item`, `ck_shipment_boxes_receipt_pair`, `ck_shipment_cards_receipt_pair`. Если добавляется таблица снимка, охватить и её изменениями триггеров. Сохранить исторические строки без box_id.
- **P03–04.** У `ck_shipment_discrepancy_kind` (0015) только missing_box/extra_box. Предложение — отдельный неизменяемый журнал попыток по FK (shipment_id, box_id), с защитой от повторов, проверкой количеств и явным результатом. Адаптировать `trg_receipt_invalidation_history`, `rehearsal_effective_box_receipt`, `trg_rehearsal_effective_closure`, `trg_rehearsal_discrepancy` и `trg_rehearsal_discrepancy_closure`. Правило «любой вид кроме missing разрешён событием» из 0064 не должно позволять закрыть расхождение состава без приёмки.
- **P04.** Сохранить `uq_request_item_active_card` WHERE reservation_active, FK source/returned_membership_id, `ck_request_item_extraction_pair`, `ck_request_item_resolution_pair`, `ck_request_item_tombstone`. Сверить статусы с `trg_request_item_history` (0017), `validate_request_reservation` (0018), `trg_target_request_composition`, `trg_target_request_consistency` (0019/20), `trg_rehearsal_parent_guard` и отложенным `trg_rehearsal_parent_fulfillment` (0025). Включить неизменность подразделения и выдачу строго по позициям. Сохранить `archive_requests_status_check`, `ck_rehearsal_grouped_parent`, `uq_archive_request_number`, `ck_archive_request_number_positive`.
- **Разрыв ORM и DDL.** В models.py ещё описаны fk_card_shipment_manifest, одиночная ArchiveRequest с `uq_card_one_active_archive_request` и `ck_archive_request_fulfillment`, снятые в 0025. ShipmentCard не отображает request_item_id и пару получения из 0013. Ориентироваться на каталог и SQL, сверить также Shipment.request_id, статусы и сырой SQL вместо генерации DDL по старой metadata.

**ACL и повтор.** `migrations/env.py:do_run_migrations`, `db/postgresql/bootstrap-principals.sql` — выделенный medarchive_migrator выполняет SET ROLE medarchive_owner. В 0058 при наличии medarchive_runtime остаются USAGE схемы и SELECT таблиц с исключениями для command_ledger и alembic_version. Отозваны CREATE у runtime, INSERT/UPDATE/DELETE/TRUNCATE/REFERENCES/TRIGGER и права на последовательности у runtime и PUBLIC. Отдельно проверить запрет CREATE для PUBLIC, последовательности 0060/0063 и новые объекты после 0058. Не полагаться на однократные GRANT/REVOKE для будущих таблиц.

У новых команд проверять владельца, SECURITY DEFINER, фиксированный безопасный search_path, квалифицированные имена, отсутствие EXECUTE у PUBLIC, старых перегрузок и внутренних функций для runtime. Выдать runtime только нужные обёртки и разрешённое чтение. Не менять существующие роли. Проверить права резервного чтения по `db/postgresql/grant-backup-read.sql`. Сохранить `trg_domain_events_append_only` и `trg_admin_audit_immutable`.

В command_ledger сохранять command_id, correlation_id, actor_user_id, command_type, input_hash, result_envelope и completed_at. В отпечаток новых контрактов включить значимые входы (коробку, количество, признак состава, выбранные UUID и причину, где применимо). Повтор после смены scope проверяет доступ заново, смена входа с тем же ключом отклоняется. 0053 сохраняет только success. Для D-042 зарегистрированная неудачная попытка должна иметь устойчивый результат без второго события при replay. Не записывать входные медицинские данные в диагностический отчёт.

## 4. Preflight и условия остановки

**Предложение, не выполнялось.** На изолированной PostgreSQL проверить чистый upgrade и обновление с 0067 на синтетических наборах. До изменений сохранить копию, восстановить её отдельно с ACL и соответствующей версией приложения. При недоказанной обратимости использовать проверенное восстановление. Не рассчитывать на downgrade через 0025. Снять согласованный снимок, повторить критические проверки под блокировками непосредственно перед переключением. В отчёте достаточно агрегатов и типов нарушений.

| Объект | Проверка до и после | Когда остановить переход |
|---|---|---|
| Карты | До появления колонки сверить все cards.id с подтверждённым источником года по UUID. После заполнения проверить NULL, FK origin, обязательность остальных полей, GROUP BY всех пяти полей HAVING count(*) > 1, сравнить множества UUID. Включить списанные и перемещённые. | Нет однозначного года, нарушены FK, есть конфликт ключа или неоднозначность нормализации. Не брать created_at, дату рождения, дату отправки или текущий год. Не объединять записи. Не включать NOT NULL до разрешения. |
| Происхождение коробки | Сопоставить boxes.id с единственным достоверным событием box.created и payload.location_id (0032), местом, типом подразделения и branch_id на момент создания. Проверить противоречия и коробки без события. Проверить доказательства первоначального года и режима отдельно, номера и состояние последовательности. | Неизвестный либо конфликтующий источник. Не определять создателя по текущему адресу, нынешнему подразделению сотрудника или содержимому. Не присваивать смешанной коробке искусственный год. |
| История состава | Для каждого membership.id проверить FK cycle→box и card, интервалы started/ended и added/removed, авторов, отсутствие пересечений, нескольких открытых циклов или активных членств, активного членства в закрытом цикле. Сверить баланс карты и коробки, списание, полку, source/returned ссылки. Сравнить до/после пары (membership UUID, box UUID) и активный состав в обе стороны. | Потеря связи, дубликат, расхождение указателей, невозможность подтвердить старую принадлежность. Не удалять пустые коробки, закрытые циклы и события. |
| Отправления | Разбить по маршруту, request_id, статусу, handed_over_at. Проверить draft/in_transit/partially_received, активные указатели, пустые коробки, старые P09 без коробок. Для каждого исторического рейса сравнить исходные строки или события с набором UUID карт по коробкам, проверить пропуски и дубли до агрегации. Сверить received_at/by, invalidations, correction_of_event_id, повторные receipt и открытые расхождения. | Несовместимая незавершённая операция, неясный состав либо противоречивое получение. Предпочтителен рубеж без таких операций. Не создавать задним числом коробки, количества, передачи и приёмки. Не переписывать завершённый P09. |
| Заявки и резерв | Для draft/submitted/processing установить заявителя и исполнителя по доступным фактам. Сверить позиции с родителем, статусы и reservation_active по 0018, группировку активных по card_id, пересечения с writeoff, custody и грузом. Сопоставить extracted/issued_pending_receipt/completed с фазой выдачи, request_item_id, card_id и приёмкой. Проверить complete_empty и отменённые без остатков. | Двойной, потерянный или зависший резерв, неустановленное подразделение, несовместимая выдача. Не сбрасывать резерв и не завершать заявку миграцией. |
| Доказательства сохранности | Сравнить по PK и двустороннему EXCEPT старые UUID и связи cards/boxes/cycles/memberships/placements/shipments/requests/items, номера, пары фактов и авторов. Отдельно сравнить неизменяемые строки domain_events, admin_security_audit, command_ledger, snapshot курьера и события коррекции. Проверить отсутствие сирот, контрольные количества по типам и воспроизводимость старого чтения после переупаковки. | Любая потеря или изменение прежнего факта, расхождение при восстановлении, нарушение ACL или отложенных проверок. Не отключать триггеры. |

Старые `adapters/postgresql/reconciliation.py:_INVENTORY/inspect_reconciliation/inspect_cutover_review_sync` и `request_reconciliation.py:_QUERY/_HISTORICAL_QUERY/plan_pending_request_mappings_sync/inspect_historical_fulfillments/backfill_pending_request_items` относятся к прежнему переходу E3/E4. Они используют циклы, три маршрута и старый формат выдачи. Не выполнять старое заполнение для UAT. Не менять зависимости установщика 0025.

## 5. Проверки и блокеры

**Выполнено в P00.** Прочитаны инструкции, статус, стратегия, план, сверка, решения и чек-лист. Проверены открытые PR №1–3, backlog и фильтры Actions. На исходном SHA запусков нет. Для отдельного PR №3 на `69122562585b316d5b6753a871dea87a391e4171` оба workflow завершились success. Этот результат относится только к тому SHA. Выполнены поиск по отслеживаемым файлам, привязка ссылок к определениям Python через AST, точечное чтение SQL, маршрутов, шаблонов и тестов, Alembic heads/history. Быстрый запуск `pytest -q tests/test_transport_manifest.py tests/test_transport_responsibility.py tests/domain/test_receipt_correction.py` — 65 passed на исходных контрактах без PostgreSQL.

### Трассировка тестов

Пути от `tests/`. Указаны существующие точки расширения. Сценарии справа предстоит добавить или адаптировать на новой голове, сохранив проверки прежних ревизий.

| Пакет | Существующие проверки | Необходимые сценарии |
|---|---|---|
| P01 | `adapters/test_postgresql_protected_intake.py:test_protected_intake` (проверяет старую сигнатуру и duplicate), `test_postgresql_card_correction.py:test_card_correction_requires_grant_and_scope/test_protected_correction_without_direct_dml`, `routers/test_postgresql_packing_integration.py:test_postgresql_branch_packing_registers_qr_and_preserves_membership_history` | Отличие каждого компонента, телефон, новая фамилия и поиск прежней, пробелы и ё, ручной ввод и повтор QR, неоднозначность, чужой баланс, отказ без коробки через HTTP и SQL, конкурентное создание, конфликт коррекции и rollback упаковки. |
| P02 | `adapters/test_postgresql_protected_packing.py:test_protected_packing/test_protected_box_writeoff_ledger`, `test_postgresql_protected_storage.py:test_repack_into_new_box_atomic/test_placement_correction_with_active_reservation`, `routers/test_postgresql_analytics.py:test_storage_projection_filters_and_empty_boxes` | Первичное и смешанное комплектование, повторное наполнение без цикла, пустая на полке, повтор списания и номера, неизменность параметров при repack, гонка за карту, история старой коробки. Год пустой и заполненной, card_correct, неверный scope, конфликт одной из карт, гонка с передачей, запрет после неё. |
| P03 | `test_transport_manifest.py:test_ordinary_box_only/test_p09_full_manifest/test_receipt_progress`, `test_transport_responsibility.py:test_transport_responsibility_per_object`, `adapters/test_postgresql_protected_drafts.py:test_protected_ordinary_transport/test_protected_shipment_discrepancy`, target_ordinary/transport и receipt_correction из индекса | Пять маршрутов и запрет остальных, неверный получатель, неактивная точка, пустая коробка, 2 из 3, ответственность обеих сущностей. 98/100, 102/100, 100/100 с неверным составом, пересчёт, повтор одного ключа, missing/extra, correction/reopen/reconfirm, запрет обхода bulk, неизменность снимка и независимость коробок. |
| P04 | `adapters/test_postgresql_protected_grouped.py:test_protected_grouped_fulfillment/test_grouped_draft_ledger_replay`, `test_postgresql_grouped_requests.py:test_grouped_partial_and_bulk_receipt/test_grouped_reservation_blocks_ordinary_box_changes`, `test_target_grouped_cutover.py:test_grouped_cutover_rejects_excluded_draft_route`, `routers/test_postgresql_grouped_http.py:test_p09_grouped_http_lifecycle` (POST item_ids) | Филиал и ЦО, чужие UUID и origin, смена scope на replay, гонка за резерв, отмена и возврат, not_found, restore, complete_empty. Неполный набор, дубли, лишняя карта, чужая позиция, несколько коробок, отказ поштучного POST и EXECUTE, атомарность выдачи и приёмки, самостоятельное последующее отправление. |
| Сквозные | `routers/test_postgresql_full_logistics_cycle.py:test_card_moves_branch_archive_central_archive_through_http_routes`, branch_search_history, interface_role_matrix, analytics, `test_postgresql_ui_browser_workspaces.py` (открывает /cards/register и отмечает карты ЦО) | Обновить рабочий маршрут регистрации, оба новых направления, запреты по ролям, историю, агрегаты, результаты поиска и печать по актуальному составу. Для новых контрактов проверять чистую установку, заполненное обновление, отказ миграции, восстановление, runtime ACL и параллельные транзакции. |

**Фикстуры и CI.** `tests/adapters/test_postgresql_shipment_workflow.py:pg_session/seed_locations`, `tests/conftest.py:pg_runtime_connection/pg_runtime_transaction/pg_runtime_pair`, `tests/pg_fixture_guard.py`, локальные Card(...), INSERT и QR в файлах индекса. Разделить синтетические данные для старых ревизий и новой головы. Проверить `tests/migrations/check_request_number_upgrade.py` (0062→0063) и `check_discrepancy_upgrade.py` (0063→head). Во втором seed создаёт карты без года и отправления в пути, verify вызывает receive и receive_box без количества. Отделить историческую проверку от нового сценария с явным отказом при неизвестном годе и от положительного обновления с подтверждёнными синтетическими данными. Проверить также `scripts/run-i01-local.sh` (явные карты, циклы, манифесты и права), `tests/adapters/test_request_guard_execution_boundary.py`. Избежать тихого skip из-за проверок старых сигнатур. В foundation полный проход начинается на 0024i и отдельно проверяется target. При добавлении ревизии обновить ожидание 0067 в `.github/workflows/postgresql.yml:135` и `i01-dedicated-migrator.yml:290` без ослабления проверок. Фильтры — отдельный PR №3.

**Открытые ворота.** Блокеров для статической инвентаризации нет. До переключения обязательны устранение несовместимости контрактов, проверка данных и следующие невыполненные шаги.

1. На изолированной PostgreSQL выполнить upgrade до фактической головы. Снять pg_constraint/pg_get_constraintdef, pg_index/pg_get_indexdef, pg_trigger/pg_get_triggerdef с tgenabled и deferred, pg_proc/pg_get_functiondef по точным regprocedure после всех патчей. Сверить владельцев, proconfig, prosecdef, ACL, PUBLIC, наследование, default privileges и эффективные has_function_privilege, has_table_privilege, has_sequence_privilege и has_schema_privilege. Проверить runtime-вызовы и запреты, SET CONSTRAINTS ALL IMMEDIATE и commit.
2. Выполнить preflight, проверку резервной копии и восстановления из раздела 4. Фактических конфликтов данных этим проходом не установлено. Если есть несовместимые записи, остановить зависимую миграцию до подтверждённого способа переноса.
3. Подтвердить оба обязательных CI на актуальном SHA задачи и ветке интеграции, проверить PR и конфликты. Локально не запускались полный pytest, интеграционные PostgreSQL, браузер, печать, HID и пользовательская приёмка. Остатки I11 сохраняются. Production не затрагивался.

## Приложение A. Индекс прямых ссылок

Для навигации по исходному SHA. Метки указывают на совпадения в тексте определения (включая SQL, имена, комментарии и старые ветви), без вывода о достижимости. Косвенные вызовы и действия приведены в разделах 1–3. Строка ↳ продолжает предыдущий файл.

| Метка | Искомые ссылки |
|---|---|
| N / F / D / O | card_number / full_name (включая сотрудников и курьеров) / date_of_birth и birth_date / origin_branch_id |
| C / M | BoxCycle, box_cycles, box_cycle_id, cycle_id, cycle_number / BoxCardMembership, box_card_memberships и membership_id |
| I / R | request_item_id / групповые заявки, позиции, резерв, item_ids и маркер grouped_fulfillment_courier_snapshot |
| T / P / B | манифест, ShipmentBox/Card, передача, транспортные команды и расхождения / receipt, receive, invalidation, reconfirm / ответственность и указатели местоположения или отправления |

Прямые ссылки в файлах миграций по тем же меткам, включая прежние тела и downgrade. В разделе 3 отдельно разобрано, какие проверки меняются при upgrade.

| Метки | Файлы по префиксу |
|---|---|
| NFDO / NFDOCM / FD | 0031 / 0001 / 0029 |
| CM | 0002, 0003, 0004, 0024g, 0024h, 0032, 0037, 0039, 0040, 0046, 0049 |
| C / M | 0024i / 0005, 0012, 0030 |
| FCM / FM | 0033, 0034, 0045 / 0041, 0048 |
| I / CMI / FMI | 0013, 0016, 0021 / 0023 / 0038 |
| F | 0042, 0043, 0065, 0066, 0067 |

В bootstrap, credentials и login_throttle маркер R означает проверку установленной схемы. Сохранить её при изменении snapshot. Имена в таблице относятся к `src/medarchive/`.

| Файл | Определения и метки |
|---|---|
| `adapters/postgresql/models.py` | `User` F, `Courier` F, `Card` NFDOTB, `Box` TB, `BoxCycle` C, `BoxCardMembership` CM, `Shipment` TP |
| ↳ | `ShipmentBox` TP, `ShipmentCard` T, `ArchiveRequest` R |
| `adapters/postgresql/receipt_correction.py` | `build_receipt_correction_event` P, `validate_box_receipt_metadata` P, `resolve_receipt_correction_event` TP, `resolve_ordinary_box_receipt_correction` P, `read_ordinary_box_receipt_correction` P, `EffectiveBoxReceipt` P, `project_effective_box_receipt` P |
| `adapters/postgresql/reconciliation.py` | `_INVENTORY` FCMIRTB |
| `adapters/postgresql/repositories.py` | `CardRepository.get_by_number` N, `CardRepository.search` NF, `CardRepository.create` NFDOB, `UserRepository.create` F |
| `adapters/postgresql/request_reconciliation.py` | `_QUERY` CMI, `HistoricalFulfillmentInventory` P, `inspect_historical_fulfillments` P, `backfill_pending_request_items` CMRT |
| `adapters/postgresql/target_grouped_cutover.py` | `_lock_cutover_inputs` CMRT, `_install_grouped_constraints` IRTP |
| `adapters/postgresql/target_manifest_sql.py` | `TARGET_MANIFEST_SQL` IRT |
| `adapters/postgresql/target_ordinary_cutover.py` | `install_ordinary_manifest_constraints_sync` CMRTPB, `rehearse_ordinary_manifest_constraints` T |
| `adapters/postgresql/target_receipt_sql.py` | `TARGET_RECEIPT_SQL` IRTPB |
| `adapters/postgresql/target_transport_cutover.py` | `install_transport_constraints_sync` CMRTPB |
| `cli.py` | `create_first_admin` F, `main` F |
| `domain/models.py` | `Card` F, `Box` O, `User.from_row` F |
| `domain/receipt_correction.py` | `ReceiptCorrectionPayload.to_event_payload` P, `ReceiptCorrectionPayload.validate_original_receipt` P |
| `domain/statuses.py` | `BoxStatus` P, `ShipmentStatus` P |
| `domain/transport_manifest.py` | `ManifestCard` IT, `Manifest` T, `validate_manifest` IT, `receipt_progress` TP |
| `domain/transport_responsibility.py` | `TransportFacts` P, `TransportResponsibility` B, `resolve_transport_responsibility` TPB |
| `repositories/base.py` | `CardRepository.find_by_name` F, `CardRepository.create` F, `BoxRepository.create` O |
| `routers/postgresql_admin.py` | `UserCreateInput` F, `UserUpdateInput` F, `_user_json` F, `create_user` F, `update_user` F, `CourierInput` F, `_courier_json` F |
| ↳ | `create_courier` F, `rename_courier` F |
| `routers/postgresql_admin_pages.py` | `_context` F, `user_detail_page` F, `users_create` F, `users_edit` F, `users_status` F, `couriers_create` F, `couriers_edit` F |
| ↳ | `_audit_object_label` F, `admin_audit_page` F, `incidents_page` F, `incident_detail_page` NFT, `card_restore_page` NF |
| `routers/postgresql_archive.py` | `_archive_context` FP, `receive_page` NFTP, `resolve_discrepancy` P, `record_discrepancy` P, `receive_box` P, `receive_confirm` P, `placement_page` NCMTB |
| ↳ | `archive_requests_page` FCMR, `archive_request_not_found` R, `unpack_requested_card` R, `fulfill_archive_requests` RT, `_central_requests_context` FP, `central_archive_request_page` NFB, `central_create_archive_requests` R |
| ↳ | `receive_resolve` P, `_grouped_enabled` R, `grouped_requests_page` NFDCMIRTPB, `grouped_central_action` R, `grouped_archive_page` NFCMRTPB, `grouped_archive_action` T, `writeoff_page` NFDMRTPB |
| `routers/postgresql_box_labels.py` | `box_label_page` FB |
| `routers/postgresql_branch.py` | `branch_receive_page` NFTP, `branch_receive_confirm` P, `branch_receive_resolve` P |
| `routers/postgresql_central_office.py` | `_context` FP, `_incoming_shipments` NFT, `central_receive_page` RP, `central_receive_confirm` P, `central_packing_page` NFCMTB, `central_transfer_page` FCMTB, `central_transfer_confirm` TB |
| ↳ | `central_draft_action` T, `central_custody_page` NCMTPB, `central_receive_resolve` P, `grouped_receive_page` NFDIRTP, `grouped_receive_confirm` RP |
| `routers/postgresql_dashboard.py` | `_dashboard_context` FP, `postgresql_dashboard` FRTPB, `_card_status` B, `_search_context` NFDCMPB, `_admin_objects` NFDCMRTPB, `admin_box_cycle_detail` NFCM, `postgresql_history_page` NFORB |
| ↳ | `card_correct_action` FD, `target_role_home` RP, `analytics_page` R, `storage_page` F, `object_history` NFPB |
| `routers/postgresql_packing.py` | `_packing_context` NFCMTPB, `_render_packing` NFMTB, `scan_card` CMB, `manual_card` NFD, `register_manual` NFD |
| `routers/postgresql_shipments.py` | `_courier_names_at_assignment` F, `_context` FP, `_manifest` NFTP, `shipment_list` FRTP, `shipment_detail` FP, `correct_receipt` P, `reconfirm_receipt` P |
| `routers/postgresql_transfer.py` | `_transfer_context` FCMTPB, `confirm_transfer` T, `finish_draft` T |
| `services/postgresql_admin_service.py` | `set_branch_active` B, `list_couriers` F, `_validate_courier_name` F, `create_courier` F, `rename_courier` F, `set_courier_active` F, `_protected_user` F |
| ↳ | `create_user` F, `update_user` F, `set_permission` R, `_validate_user_fields` F |
| `services/postgresql_archive_workflow.py` | `create_requests` TB, `mark_not_found` TB, `place_box` RB, `move_box` CMRB, `place_card` CMRTB, `remove_card_from_shelf` RB, `remove_box_from_shelf` CB |
| `services/postgresql_bootstrap.py` | `ensure_system_locations` R |
| `services/postgresql_card_correction.py` | `_authorized_card` PB, `correct` FDR |
| `services/postgresql_card_custody.py` | `_protected_transition` R, `mark_external` B, `return_to_central_office` B, `_assert_available_at_central_office` MRTPB |
| `services/postgresql_card_intake.py` | `parse_payload` NFD, `inspect_from_qr` NFDB, `_protected_registration` NFDR, `register_from_qr` NFDB, `register_manual` NFDB, `_create_card` NFDOB |
| `services/postgresql_card_writeoff.py` | `_actor` F, `_event` F, `submit` MRTPB, `execute` FMRTPB, `restore` FMRTPB |
| `services/postgresql_credentials.py` | `protected_credential` R, `audit_auth` R |
| `services/postgresql_dashboard_read.py` | `QUEUE_SQL` RTP, `queue_summary` RTPB, `movement_series` ITP, `storage_rows` NFCMB, `storage_detail` NFDCMRTPB |
| `services/postgresql_grouped_requests.py` | `_draft` R, `_replace_items` RTPB, `_protected_draft` R, `create_draft` R, `submit` R, `_protected_process` R, `start_processing` CMRB |
| ↳ | `_processing_item` R, `complete_empty` R, `_finish_if_no_extracted` R, `remove_item` MR, `restore_item` CMR, `_protected_fulfill` R, `create_fulfillment_draft` FMIRTPB |
| ↳ | `_fulfillment_draft` R, `change_fulfillment_courier` FR, `handover` FMIRTPB, `confirm_item_receipt` RP, `confirm_bulk_receipt` IRTPB, `mark_not_found` R, `cancel` CMRT |
| `services/postgresql_login_throttle.py` | `_protected` R |
| `services/postgresql_manifest.py` | `manifest_cards` NCMT |
| `services/postgresql_receive_queries.py` | `exception_shipments` NFTP |
| `services/postgresql_reservations.py` | `has_grouped_reservation` R, `box_has_grouped_reservation` CMR |
| `services/postgresql_responsibility.py` | `CurrentResponsibility` B, `current_responsibilities` FB |
| `services/postgresql_shipment_workflow.py` | `create_box` CMRTB, `write_off_box` CMTB, `add_card_to_box` CMRTB, `remove_card_from_box` CMRTB, `repack_archive_cards` B, `_protected_draft` T, `create_draft` F |
| ↳ | `edit_box_draft` T, `add_box` CMRTB, `add_standalone_card` TB, `_protected_transport` T, `hand_over` FCMRTPB, `_protected_discrepancy` TP, `record_box_discrepancy` TP |
| ↳ | `resolve_box_discrepancy` TP, `correct_box_receipt` TP, `reconfirm_box_receipt` TPB, `receive_box` CMTPB, `_complete_box_shipment` TP, `_target_box_manifest` T, `receive` TP |
| ↳ | `resolve_exception` P, `_receive` CMRTPB, `_has_active_manifest_box` T, `_has_active_manifest_card` T, `_active_membership` CM |

## Приложение Б. Индекс тестов и фикстур

Пути от `tests/`. Метки относятся ко всему файлу, включая синтетические данные и строки SQL. Прочерк означает отсутствие отдельно выделенного помощника в индексе. В двух manifest_checker проверяется список тестов CI. Наличие ссылки не подтверждает покрытие целевого поведения.

| Файл | Метки | Вспомогательные определения с прямыми ссылками |
|---|---|---|
| `adapters/test_p09_manifest_guards.py` | NFDORB | — |
| `adapters/test_postgresql_card_correction.py` | NFDOB | — |
| `adapters/test_postgresql_card_writeoff.py` | NFDOB | — |
| `adapters/test_postgresql_card_writeoff_execution.py` | NFDORB | — |
| `adapters/test_postgresql_grouped_requests.py` | NFDOCMRTPB | — |
| `adapters/test_postgresql_models.py` | FCMRTPB | — |
| `adapters/test_postgresql_protected_custody.py` | NFDOB | — |
| `adapters/test_postgresql_protected_directory.py` | F | — |
| `adapters/test_postgresql_protected_drafts.py` | NFDOTPB | — |
| `adapters/test_postgresql_protected_grouped.py` | NFDOCMIRTPB | — |
| `adapters/test_postgresql_protected_intake.py` | NFDB | — |
| `adapters/test_postgresql_protected_packing.py` | NFDOCMB | — |
| `adapters/test_postgresql_protected_storage.py` | NFDOCMRB | — |
| `adapters/test_postgresql_reconciliation.py` | NFDOCIRTB | — |
| `adapters/test_postgresql_request_reconciliation.py` | NFDORTPB | — |
| `adapters/test_postgresql_schema_integration.py` | NFDOCMRTPB | `_seed_transit_card` |
| `adapters/test_postgresql_shipment_workflow.py` | NFDOCMTPB | `seed_locations` |
| `adapters/test_receipt_correction_event.py` | P | `original_receipt`, `build`, `stored_correction_pair` |
| `adapters/test_receipt_invalidation_storage.py` | P | — |
| `adapters/test_request_deferred_guards.py` | NFDORB | — |
| `adapters/test_request_item_history_guard.py` | NFDORB | — |
| `adapters/test_target_grouped_cutover.py` | NFDOIRTPB | — |
| `adapters/test_target_manifest_sql.py` | NFDOIRTB | — |
| `adapters/test_target_ordinary_cutover.py` | NFDOTPB | — |
| `adapters/test_target_receipt_sql.py` | NFDOTPB | — |
| `adapters/test_target_transport_cutover.py` | PB | — |
| `adapters/test_target_transport_pointer.py` | NFDOTPB | — |
| `adapters/test_transport_history.py` | NFDOB | — |
| `domain/test_models.py` | FO | — |
| `domain/test_receipt_correction.py` | P | `original_receipt_fields` |
| `domain/test_statuses.py` | P | — |
| `migrations/check_discrepancy_upgrade.py` | NFDOTPB | `seed`, `verify` |
| `migrations/check_request_number_upgrade.py` | NFDOIRTPB | `seed`, `verify` |
| `routers/test_postgresql_admin_integration.py` | NFDOCMTPB | — |
| `routers/test_postgresql_admin_role_matrix.py` | F | — |
| `routers/test_postgresql_analytics.py` | NFDOB | — |
| `routers/test_postgresql_archive_fulfillment.py` | NFDOTPB | — |
| `routers/test_postgresql_archive_integration.py` | NFDOPB | — |
| `routers/test_postgresql_branch_search_history.py` | NFDOPB | — |
| `routers/test_postgresql_central_custody.py` | NFDOMTPB | — |
| `routers/test_postgresql_central_requests.py` | NFDOPB | — |
| `routers/test_postgresql_dashboard.py` | F | — |
| `routers/test_postgresql_full_logistics_cycle.py` | NFDCMRTPB | — |
| `routers/test_postgresql_grouped_http.py` | NFDOIRTPB | — |
| `routers/test_postgresql_history.py` | F | — |
| `routers/test_postgresql_incident_pages.py` | NFDOTPB | — |
| `routers/test_postgresql_interface_role_matrix.py` | FPB | — |
| `routers/test_postgresql_packing_integration.py` | NFDOCMB | — |
| `routers/test_postgresql_packing_page_integration.py` | F | — |
| `routers/test_postgresql_transfer_integration.py` | FP | — |
| `routers/test_postgresql_writeoff.py` | NFDOB | — |
| `services/test_postgresql_admin_service.py` | F | — |
| `test_cli.py` | F | — |
| `test_i01_manifest_checker.py` | T | — |
| `test_i01_pg_runtime_identity.py` | NFOCMRTB | — |
| `test_i02_manifest_checker.py` | T | — |
| `test_i02_request_items.py` | NR | — |
| `test_i02_shipment_discrepancies.py` | T | `insert` |
| `test_i02_shipment_receipt_links.py` | IRTP | — |
| `test_postgresql_ui_browser_workspaces.py` | NFDRP | `postgres_browser_server`, `_assert_status_contrast` |
| `test_transport_manifest.py` | ITP | — |
| `test_transport_responsibility.py` | TPB | — |
