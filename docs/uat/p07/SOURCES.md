# Техническая опись P07

Срез 0069. Ссылка указывает на объявление. Статическая опись включает условные ветви и шаблоны без активного вызова. Факт открытия, отправку и применимость определять по [сценариям](../P07-SCREEN-INVENTORY.md) и [матрице](README.md). Программный JSON API управления выделен префиксом /api/admin. Он не образует дополнительное рабочее место.

## HTTP

| Метод | Маршрут | Обработчик |
|---|---|---|
| GET | `/` | [main.py:81](../../../src/medarchive/main.py#L81) · root |
| GET | `/login` | [auth.py:20](../../../src/medarchive/routers/auth.py#L20) · login_page |
| POST | `/login` | [auth.py:25](../../../src/medarchive/routers/auth.py#L25) · login |
| POST | `/logout` | [auth.py:94](../../../src/medarchive/routers/auth.py#L94) · logout |
| GET | `/password/change` | [auth.py:108](../../../src/medarchive/routers/auth.py#L108) · password_change_page |
| POST | `/password/change` | [auth.py:116](../../../src/medarchive/routers/auth.py#L116) · password_change |
| GET | `/api/admin/branches` | [postgresql_admin.py:66](../../../src/medarchive/routers/postgresql_admin.py#L66) · list_branches |
| POST | `/api/admin/branches` | [postgresql_admin.py:73](../../../src/medarchive/routers/postgresql_admin.py#L73) · create_branch |
| PUT | `/api/admin/branches/{branch_id}` | [postgresql_admin.py:93](../../../src/medarchive/routers/postgresql_admin.py#L93) · update_branch |
| POST | `/api/admin/branches/{branch_id}/deactivate` | [postgresql_admin.py:116](../../../src/medarchive/routers/postgresql_admin.py#L116) · deactivate_branch |
| POST | `/api/admin/branches/{branch_id}/activate` | [postgresql_admin.py:137](../../../src/medarchive/routers/postgresql_admin.py#L137) · activate_branch |
| GET | `/api/admin/users` | [postgresql_admin.py:152](../../../src/medarchive/routers/postgresql_admin.py#L152) · list_users |
| POST | `/api/admin/users` | [postgresql_admin.py:159](../../../src/medarchive/routers/postgresql_admin.py#L159) · create_user |
| PUT | `/api/admin/users/{user_id}` | [postgresql_admin.py:187](../../../src/medarchive/routers/postgresql_admin.py#L187) · update_user |
| GET | `/api/admin/couriers` | [postgresql_admin.py:241](../../../src/medarchive/routers/postgresql_admin.py#L241) · list_couriers |
| POST | `/api/admin/couriers` | [postgresql_admin.py:248](../../../src/medarchive/routers/postgresql_admin.py#L248) · create_courier |
| PUT | `/api/admin/couriers/{courier_id}` | [postgresql_admin.py:265](../../../src/medarchive/routers/postgresql_admin.py#L265) · rename_courier |
| POST | `/api/admin/couriers/{courier_id}/status` | [postgresql_admin.py:285](../../../src/medarchive/routers/postgresql_admin.py#L285) · set_courier_status |
| PUT | `/api/admin/users/{user_id}/permissions/{code}` | [postgresql_admin.py:307](../../../src/medarchive/routers/postgresql_admin.py#L307) · set_card_correct |
| POST | `/api/admin/users/{user_id}/reset-password` | [postgresql_admin.py:331](../../../src/medarchive/routers/postgresql_admin.py#L331) · reset_user_password |
| GET | `/admin` | [postgresql_admin_pages.py:67](../../../src/medarchive/routers/postgresql_admin_pages.py#L67) · admin_home |
| GET | `/admin/branches` | [postgresql_admin_pages.py:79](../../../src/medarchive/routers/postgresql_admin_pages.py#L79) · branches_page |
| POST | `/admin/branches` | [postgresql_admin_pages.py:105](../../../src/medarchive/routers/postgresql_admin_pages.py#L105) · branches_create |
| POST | `/admin/branches/{branch_id}/edit` | [postgresql_admin_pages.py:129](../../../src/medarchive/routers/postgresql_admin_pages.py#L129) · branches_edit |
| POST | `/admin/branches/{branch_id}/status` | [postgresql_admin_pages.py:158](../../../src/medarchive/routers/postgresql_admin_pages.py#L158) · branches_status |
| POST | `/admin/system-unit/{unit_id}` | [postgresql_admin_pages.py:183](../../../src/medarchive/routers/postgresql_admin_pages.py#L183) · system_unit_change |
| GET | `/admin/users` | [postgresql_admin_pages.py:220](../../../src/medarchive/routers/postgresql_admin_pages.py#L220) · users_page |
| GET | `/admin/users/{user_id}` | [postgresql_admin_pages.py:240](../../../src/medarchive/routers/postgresql_admin_pages.py#L240) · user_detail_page |
| POST | `/admin/users` | [postgresql_admin_pages.py:270](../../../src/medarchive/routers/postgresql_admin_pages.py#L270) · users_create |
| POST | `/admin/users/{user_id}/edit` | [postgresql_admin_pages.py:317](../../../src/medarchive/routers/postgresql_admin_pages.py#L317) · users_edit |
| POST | `/admin/users/{user_id}/status` | [postgresql_admin_pages.py:377](../../../src/medarchive/routers/postgresql_admin_pages.py#L377) · users_status |
| POST | `/admin/users/{user_id}/reset-password` | [postgresql_admin_pages.py:393](../../../src/medarchive/routers/postgresql_admin_pages.py#L393) · users_reset_password |
| POST | `/admin/users/{user_id}/permissions/{code}` | [postgresql_admin_pages.py:407](../../../src/medarchive/routers/postgresql_admin_pages.py#L407) · users_card_correct |
| GET | `/admin/couriers` | [postgresql_admin_pages.py:430](../../../src/medarchive/routers/postgresql_admin_pages.py#L430) · couriers_page |
| POST | `/admin/couriers` | [postgresql_admin_pages.py:451](../../../src/medarchive/routers/postgresql_admin_pages.py#L451) · couriers_create |
| POST | `/admin/couriers/{courier_id}/edit` | [postgresql_admin_pages.py:470](../../../src/medarchive/routers/postgresql_admin_pages.py#L470) · couriers_edit |
| POST | `/admin/couriers/{courier_id}/status` | [postgresql_admin_pages.py:492](../../../src/medarchive/routers/postgresql_admin_pages.py#L492) · couriers_status |
| GET | `/admin/sections` | [postgresql_admin_pages.py:514](../../../src/medarchive/routers/postgresql_admin_pages.py#L514) · shelves_page |
| POST | `/admin/sections` | [postgresql_admin_pages.py:544](../../../src/medarchive/routers/postgresql_admin_pages.py#L544) · shelves_create |
| POST | `/admin/sections/{shelf_id}/edit` | [postgresql_admin_pages.py:567](../../../src/medarchive/routers/postgresql_admin_pages.py#L567) · shelves_edit |
| POST | `/admin/sections/{shelf_id}/status` | [postgresql_admin_pages.py:593](../../../src/medarchive/routers/postgresql_admin_pages.py#L593) · shelves_status |
| POST | `/admin/archive-section` | [postgresql_admin_pages.py:615](../../../src/medarchive/routers/postgresql_admin_pages.py#L615) · archive_section_change |
| GET | `/admin/audit` | [postgresql_admin_pages.py:699](../../../src/medarchive/routers/postgresql_admin_pages.py#L699) · admin_audit_page |
| GET | `/admin/incidents` | [postgresql_admin_pages.py:829](../../../src/medarchive/routers/postgresql_admin_pages.py#L829) · incidents_page |
| GET | `/admin/incidents/{shipment_id}` | [postgresql_admin_pages.py:863](../../../src/medarchive/routers/postgresql_admin_pages.py#L863) · incident_detail_page |
| GET | `/admin/card-restore` | [postgresql_admin_pages.py:941](../../../src/medarchive/routers/postgresql_admin_pages.py#L941) · card_restore_page |
| POST | `/admin/card-restore` | [postgresql_admin_pages.py:958](../../../src/medarchive/routers/postgresql_admin_pages.py#L958) · card_restore_action |
| GET | `/receive` | [postgresql_archive.py:101](../../../src/medarchive/routers/postgresql_archive.py#L101) · receive_page |
| POST | `/receive/discrepancy/resolve` | [postgresql_archive.py:259](../../../src/medarchive/routers/postgresql_archive.py#L259) · resolve_discrepancy |
| POST | `/receive/discrepancy` | [postgresql_archive.py:282](../../../src/medarchive/routers/postgresql_archive.py#L282) · record_discrepancy |
| POST | `/receive/box` | [postgresql_archive.py:315](../../../src/medarchive/routers/postgresql_archive.py#L315) · receive_box |
| GET | `/placement` | [postgresql_archive.py:348](../../../src/medarchive/routers/postgresql_archive.py#L348) · placement_page |
| POST | `/placement/repack` | [postgresql_archive.py:492](../../../src/medarchive/routers/postgresql_archive.py#L492) · repack_archive_cards |
| POST | `/placement/add-card` | [postgresql_archive.py:521](../../../src/medarchive/routers/postgresql_archive.py#L521) · archive_add_card_to_internal_box |
| POST | `/placement/remove-card-from-box` | [postgresql_archive.py:549](../../../src/medarchive/routers/postgresql_archive.py#L549) · archive_remove_card_from_internal_box |
| POST | `/placement/new-internal-box` | [postgresql_archive.py:577](../../../src/medarchive/routers/postgresql_archive.py#L577) · create_internal_box |
| POST | `/placement/box` | [postgresql_archive.py:611](../../../src/medarchive/routers/postgresql_archive.py#L611) · place_box |
| POST | `/placement/correct-box` | [postgresql_archive.py:645](../../../src/medarchive/routers/postgresql_archive.py#L645) · correct_box_placement |
| POST | `/placement/move-box` | [postgresql_archive.py:670](../../../src/medarchive/routers/postgresql_archive.py#L670) · move_box |
| POST | `/placement/batch-boxes` | [postgresql_archive.py:697](../../../src/medarchive/routers/postgresql_archive.py#L697) · batch_place_boxes |
| POST | `/placement/card` | [postgresql_archive.py:725](../../../src/medarchive/routers/postgresql_archive.py#L725) · place_card |
| POST | `/placement/remove-box` | [postgresql_archive.py:753](../../../src/medarchive/routers/postgresql_archive.py#L753) · remove_box_from_shelf |
| POST | `/placement/write-off-box` | [postgresql_archive.py:778](../../../src/medarchive/routers/postgresql_archive.py#L778) · archive_write_off_box |
| POST | `/placement/remove-card` | [postgresql_archive.py:807](../../../src/medarchive/routers/postgresql_archive.py#L807) · remove_card_from_shelf |
| GET | `/requests` | [postgresql_archive.py:828](../../../src/medarchive/routers/postgresql_archive.py#L828) · archive_requests_page |
| GET | `/requests/new` | [postgresql_archive.py:866](../../../src/medarchive/routers/postgresql_archive.py#L866) · central_archive_request_page |
| GET | `/requests/grouped` | [postgresql_archive.py:878](../../../src/medarchive/routers/postgresql_archive.py#L878) · grouped_requests_page |
| POST | `/requests/grouped/{action}` | [postgresql_archive.py:973](../../../src/medarchive/routers/postgresql_archive.py#L973) · grouped_central_action |
| GET | `/requests/archive/grouped` | [postgresql_archive.py:1017](../../../src/medarchive/routers/postgresql_archive.py#L1017) · grouped_archive_page |
| POST | `/requests/archive/grouped/{action}` | [postgresql_archive.py:1125](../../../src/medarchive/routers/postgresql_archive.py#L1125) · grouped_archive_action |
| GET | `/writeoff` | [postgresql_archive.py:1197](../../../src/medarchive/routers/postgresql_archive.py#L1197) · writeoff_page |
| POST | `/writeoff/{action}` | [postgresql_archive.py:1261](../../../src/medarchive/routers/postgresql_archive.py#L1261) · writeoff_action |
| GET | `/boxes/{box_id}/register` | [postgresql_box_labels.py:17](../../../src/medarchive/routers/postgresql_box_labels.py#L17) · box_label_page |
| GET | `/boxes/{box_id}/label` | [postgresql_box_labels.py:18](../../../src/medarchive/routers/postgresql_box_labels.py#L18) · box_label_page |
| GET | `/branch/receive` | [postgresql_branch.py:14](../../../src/medarchive/routers/postgresql_branch.py#L14) · branch_receive_page |
| GET | `/central/packing` | [postgresql_central_office.py:82](../../../src/medarchive/routers/postgresql_central_office.py#L82) · central_packing_page |
| POST | `/central/packing/new-box` | [postgresql_central_office.py:157](../../../src/medarchive/routers/postgresql_central_office.py#L157) · central_create_box |
| POST | `/central/packing/add-card` | [postgresql_central_office.py:192](../../../src/medarchive/routers/postgresql_central_office.py#L192) · central_add_card |
| POST | `/central/packing/remove-card` | [postgresql_central_office.py:213](../../../src/medarchive/routers/postgresql_central_office.py#L213) · central_remove_card |
| POST | `/central/packing/write-off-box` | [postgresql_central_office.py:234](../../../src/medarchive/routers/postgresql_central_office.py#L234) · central_write_off_box |
| GET | `/central/transfer` | [postgresql_central_office.py:256](../../../src/medarchive/routers/postgresql_central_office.py#L256) · central_transfer_page |
| POST | `/central/transfer/draft` | [postgresql_central_office.py:324](../../../src/medarchive/routers/postgresql_central_office.py#L324) · central_transfer_confirm |
| POST | `/central/transfer/confirm` | [postgresql_central_office.py:325](../../../src/medarchive/routers/postgresql_central_office.py#L325) · central_transfer_confirm |
| POST | `/central/transfer/draft/{shipment_id}/edit` | [postgresql_central_office.py:390](../../../src/medarchive/routers/postgresql_central_office.py#L390) · central_draft_action |
| POST | `/central/transfer/draft/{shipment_id}/cancel` | [postgresql_central_office.py:391](../../../src/medarchive/routers/postgresql_central_office.py#L391) · central_draft_action |
| POST | `/central/transfer/draft/{shipment_id}/handover` | [postgresql_central_office.py:392](../../../src/medarchive/routers/postgresql_central_office.py#L392) · central_draft_action |
| GET | `/central/custody` | [postgresql_central_office.py:430](../../../src/medarchive/routers/postgresql_central_office.py#L430) · central_custody_page |
| POST | `/central/custody/mark` | [postgresql_central_office.py:503](../../../src/medarchive/routers/postgresql_central_office.py#L503) · central_mark_external |
| POST | `/central/custody/return` | [postgresql_central_office.py:536](../../../src/medarchive/routers/postgresql_central_office.py#L536) · central_return_external |
| GET | `/central/receive` | [postgresql_central_office.py:559](../../../src/medarchive/routers/postgresql_central_office.py#L559) · grouped_receive_page |
| GET | `/central/receive/grouped` | [postgresql_central_office.py:560](../../../src/medarchive/routers/postgresql_central_office.py#L560) · grouped_receive_page |
| GET | `/dashboard` | [postgresql_dashboard.py:140](../../../src/medarchive/routers/postgresql_dashboard.py#L140) · postgresql_dashboard |
| GET | `/admin/objects/boxes/{box_id}/cycles/{cycle_id}` | [postgresql_dashboard.py:673](../../../src/medarchive/routers/postgresql_dashboard.py#L673) · admin_box_cycle_detail |
| GET | `/search` | [postgresql_dashboard.py:732](../../../src/medarchive/routers/postgresql_dashboard.py#L732) · postgresql_search_page |
| GET | `/search/results` | [postgresql_dashboard.py:752](../../../src/medarchive/routers/postgresql_dashboard.py#L752) · postgresql_search_results |
| POST | `/search` | [postgresql_dashboard.py:771](../../../src/medarchive/routers/postgresql_dashboard.py#L771) · postgresql_search_submit |
| GET | `/history` | [postgresql_dashboard.py:782](../../../src/medarchive/routers/postgresql_dashboard.py#L782) · postgresql_history_page |
| GET | `/cards/{card_id}/correct` | [postgresql_dashboard.py:981](../../../src/medarchive/routers/postgresql_dashboard.py#L981) · card_correct_page |
| POST | `/cards/{card_id}/correct` | [postgresql_dashboard.py:999](../../../src/medarchive/routers/postgresql_dashboard.py#L999) · card_correct_action |
| GET | `/analytics` | [postgresql_dashboard.py:1070](../../../src/medarchive/routers/postgresql_dashboard.py#L1070) · analytics_page |
| GET | `/analytics/storage` | [postgresql_dashboard.py:1109](../../../src/medarchive/routers/postgresql_dashboard.py#L1109) · analytics_storage_v5 |
| GET | `/storage/occupancy` | [postgresql_dashboard.py:1157](../../../src/medarchive/routers/postgresql_dashboard.py#L1157) · storage_page |
| GET | `/storage` | [postgresql_dashboard.py:1158](../../../src/medarchive/routers/postgresql_dashboard.py#L1158) · storage_page |
| GET | `/history/{kind}/{object_id}` | [postgresql_dashboard.py:1237](../../../src/medarchive/routers/postgresql_dashboard.py#L1237) · object_history |
| GET | `/packing` | [postgresql_packing.py:180](../../../src/medarchive/routers/postgresql_packing.py#L180) · packing_page |
| POST | `/packing/new-box` | [postgresql_packing.py:193](../../../src/medarchive/routers/postgresql_packing.py#L193) · create_box |
| POST | `/packing/scan-card` | [postgresql_packing.py:234](../../../src/medarchive/routers/postgresql_packing.py#L234) · scan_card |
| POST | `/packing/manual-card` | [postgresql_packing.py:292](../../../src/medarchive/routers/postgresql_packing.py#L292) · manual_card |
| POST | `/packing/lookup` | [postgresql_packing.py:331](../../../src/medarchive/routers/postgresql_packing.py#L331) · packing_lookup |
| POST | `/packing/add-existing` | [postgresql_packing.py:342](../../../src/medarchive/routers/postgresql_packing.py#L342) · add_existing_card |
| POST | `/packing/remove-card` | [postgresql_packing.py:372](../../../src/medarchive/routers/postgresql_packing.py#L372) · remove_card |
| POST | `/packing/write-off-box` | [postgresql_packing.py:401](../../../src/medarchive/routers/postgresql_packing.py#L401) · write_off_box |
| POST | `/packing/year` | [postgresql_packing.py:423](../../../src/medarchive/routers/postgresql_packing.py#L423) · change_year |
| POST | `/packing/resolve-qr` | [postgresql_packing.py:440](../../../src/medarchive/routers/postgresql_packing.py#L440) · resolve_qr |
| GET | `/shipments` | [postgresql_shipments.py:153](../../../src/medarchive/routers/postgresql_shipments.py#L153) · shipment_list |
| GET | `/shipments/{shipment_id}` | [postgresql_shipments.py:264](../../../src/medarchive/routers/postgresql_shipments.py#L264) · shipment_detail |
| POST | `/shipments/{shipment_id}/correct-receipt` | [postgresql_shipments.py:333](../../../src/medarchive/routers/postgresql_shipments.py#L333) · correct_receipt |
| GET | `/transfer` | [postgresql_transfer.py:189](../../../src/medarchive/routers/postgresql_transfer.py#L189) · transfer_page |
| POST | `/transfer/drafts` | [postgresql_transfer.py:204](../../../src/medarchive/routers/postgresql_transfer.py#L204) · create_draft_batch |
| POST | `/transfer/draft` | [postgresql_transfer.py:253](../../../src/medarchive/routers/postgresql_transfer.py#L253) · confirm_transfer |
| POST | `/transfer/confirm` | [postgresql_transfer.py:254](../../../src/medarchive/routers/postgresql_transfer.py#L254) · confirm_transfer |
| POST | `/transfer/draft/{shipment_id}/handover` | [postgresql_transfer.py:325](../../../src/medarchive/routers/postgresql_transfer.py#L325) · finish_draft |
| POST | `/transfer/draft/{shipment_id}/cancel` | [postgresql_transfer.py:326](../../../src/medarchive/routers/postgresql_transfer.py#L326) · finish_draft |
| POST | `/transfer/draft/{shipment_id}/edit` | [postgresql_transfer.py:356](../../../src/medarchive/routers/postgresql_transfer.py#L356) · edit_draft |

## Формы, таблицы и панели

F — форма и исходный action, затем имена полей (звёздочка означает буквальный required, тильда — hidden). Передаваемые через form= элементы вне тега, макросы и JS-ветви проверять по ссылке и DOM. D — dialog, S — details, T — table, N — nav. Для составных шаблонов опись разнесена по файлам. Отдельно приведены динамические и унаследованные вызовы браузерных окон.

| ID | Шаблон | Узел / поля |
|---|---|---|
| T001 | [postgresql_audit.html:7](../../../src/medarchive/templates/admin/postgresql_audit.html#L7) | `table data admin-v6-table admin-audit-table` |
| T002 | [postgresql_box_cycle.html:9](../../../src/medarchive/templates/admin/postgresql_box_cycle.html#L9) | `table data admin-v6-table` |
| T003 | [postgresql_box_cycle.html:13](../../../src/medarchive/templates/admin/postgresql_box_cycle.html#L13) | `table data admin-v6-table` |
| F001 | [postgresql_branches.html:8](../../../src/medarchive/templates/admin/postgresql_branches.html#L8) | `POST /admin/system-unit/{{ fixed_item.id }} · command_id~, action~, name*` |
| F002 | [postgresql_branches.html:15](../../../src/medarchive/templates/admin/postgresql_branches.html#L15) | `POST /admin/system-unit/{{ fixed_item.id }} · command_id~, action~, is_active~` |
| F003 | [postgresql_branches.html:20](../../../src/medarchive/templates/admin/postgresql_branches.html#L20) | `POST {{ '/admin/branches/' ~ selected_item.id ~ '/edit' if selected_item else '/admin/branches' }} · command_id~, name*, code*, branch-type` |
| F004 | [postgresql_branches.html:28](../../../src/medarchive/templates/admin/postgresql_branches.html#L28) | `POST /admin/branches/{{ selected_item.id }}/status · command_id~, is_active~` |
| T004 | [postgresql_branches.html:40](../../../src/medarchive/templates/admin/postgresql_branches.html#L40) | `table data admin-v6-table` |
| F005 | [postgresql_card_restore.html:6](../../../src/medarchive/templates/admin/postgresql_card_restore.html#L6) | `GET /admin/card-restore · query*` |
| F006 | [postgresql_card_restore.html:9](../../../src/medarchive/templates/admin/postgresql_card_restore.html#L9) | `POST /admin/card-restore · command_id~, card_id~, reason*` |
| F007 | [postgresql_couriers.html:7](../../../src/medarchive/templates/admin/postgresql_couriers.html#L7) | `POST {{ '/admin/couriers/' ~ selected_item.id ~ '/edit' if selected_item else '/admin/couriers' }} · command_id~, full_name*` |
| F008 | [postgresql_couriers.html:13](../../../src/medarchive/templates/admin/postgresql_couriers.html#L13) | `POST /admin/couriers/{{ selected_item.id }}/status · command_id~, is_active~` |
| T005 | [postgresql_couriers.html:23](../../../src/medarchive/templates/admin/postgresql_couriers.html#L23) | `table data admin-v6-table` |
| T006 | [postgresql_incident_detail.html:72](../../../src/medarchive/templates/admin/postgresql_incident_detail.html#L72) | `table admin-incident-cargo-table` |
| T007 | [postgresql_incidents.html:22](../../../src/medarchive/templates/admin/postgresql_incidents.html#L22) | `table admin-incidents-table` |
| T008 | [postgresql_objects.html:7](../../../src/medarchive/templates/admin/postgresql_objects.html#L7) | `table data admin-v6-table` |
| T009 | [postgresql_objects.html:9](../../../src/medarchive/templates/admin/postgresql_objects.html#L9) | `table data admin-v6-table` |
| T010 | [postgresql_objects.html:11](../../../src/medarchive/templates/admin/postgresql_objects.html#L11) | `table data admin-v6-table` |
| S001 | [postgresql_objects.html:13](../../../src/medarchive/templates/admin/postgresql_objects.html#L13) | `details ` |
| T011 | [postgresql_objects.html:14](../../../src/medarchive/templates/admin/postgresql_objects.html#L14) | `table data admin-v6-table` |
| F009 | [postgresql_objects.html:23](../../../src/medarchive/templates/admin/postgresql_objects.html#L23) | `GET /search · registry~, query` |
| S002 | [postgresql_objects.html:25](../../../src/medarchive/templates/admin/postgresql_objects.html#L25) | `details admin-v6-row` |
| T012 | [postgresql_objects_rows.html:1](../../../src/medarchive/templates/admin/postgresql_objects_rows.html#L1) | `table data admin-v6-table` |
| F010 | [postgresql_shelves.html:9](../../../src/medarchive/templates/admin/postgresql_shelves.html#L9) | `POST /admin/archive-section · command_id~, action~, section_id~, name*` |
| F011 | [postgresql_shelves.html:17](../../../src/medarchive/templates/admin/postgresql_shelves.html#L17) | `POST /admin/archive-section · command_id~, action~, section_id~, is_active~` |
| F012 | [postgresql_shelves.html:25](../../../src/medarchive/templates/admin/postgresql_shelves.html#L25) | `POST {{ '/admin/sections/' ~ selected_item.id ~ '/edit' if selected_item else '/admin/sections' }} · command_id~, section_name*, section_name*, shelf_name*` |
| F013 | [postgresql_shelves.html:36](../../../src/medarchive/templates/admin/postgresql_shelves.html#L36) | `POST /admin/sections/{{ selected_item.id }}/status · command_id~, is_active~` |
| T013 | [postgresql_shelves.html:48](../../../src/medarchive/templates/admin/postgresql_shelves.html#L48) | `table data admin-v6-table` |
| N001 | [postgresql_user_detail.html:7](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L7) | `nav Вкладки карточки сотрудника` |
| F014 | [postgresql_user_detail.html:17](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L17) | `POST /admin/users/{{ u.id }}/edit · command_id~, return_detail~, is_active~, full_name*, role, branch_id, profile-system-unit, admin_password` |
| F015 | [postgresql_user_detail.html:29](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L29) | `POST /admin/users/{{ u.id }}/status · command_id~, is_active~, admin_password*` |
| D001 | [postgresql_user_detail.html:31](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L31) | `dialog admin-status-dialog` |
| F016 | [postgresql_user_detail.html:40](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L40) | `POST /admin/users/{{ u.id }}/reset-password · command_id~, admin_password*` |
| D002 | [postgresql_user_detail.html:42](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L42) | `dialog admin-reset-dialog` |
| F017 | [postgresql_user_detail.html:48](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L48) | `POST /admin/users/{{ u.id }}/permissions/card_correct · command_id~, enabled~` |
| F018 | [postgresql_user_detail.html:57](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L57) | `POST /admin/users/{{ u.id }}/permissions/dashboard_view · command_id~, enabled~` |
| S003 | [postgresql_user_detail.html:65](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L65) | `details admin-v6-row` |
| F019 | [postgresql_user_detail.html:68](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L68) | `POST /admin/users/{{ u.id }}/permissions/card_writeoff_execute · command_id~, enabled~` |
| F020 | [postgresql_user_detail.html:77](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L77) | `POST /admin/users/{{ u.id }}/permissions/placement_correct · command_id~, enabled~` |
| T014 | [postgresql_user_detail.html:90](../../../src/medarchive/templates/admin/postgresql_user_detail.html#L90) | `table data admin-v6-table` |
| F021 | [postgresql_users.html:7](../../../src/medarchive/templates/admin/postgresql_users.html#L7) | `POST /admin/users · command_id~, username*, full_name*, password*, role*, branch_id, admin-system-unit, admin_password` |
| T015 | [postgresql_users.html:28](../../../src/medarchive/templates/admin/postgresql_users.html#L28) | `table data admin-v6-table` |
| N002 | [analytics_storage_v5.html:6](../../../src/medarchive/templates/analytics_storage_v5.html#L6) | `nav Вид реестра` |
| F022 | [analytics_storage_v5.html:11](../../../src/medarchive/templates/analytics_storage_v5.html#L11) | `GET /analytics/storage · view~, sort~, section, shelf, placement, number` |
| F023 | [analytics_storage_v5.html:37](../../../src/medarchive/templates/analytics_storage_v5.html#L37) | `GET текущий URL · view~, {{ key }}~, sort` |
| T016 | [analytics_storage_v5.html:38](../../../src/medarchive/templates/analytics_storage_v5.html#L38) | `table dashboard-table` |
| T017 | [analytics_storage_v5.html:44](../../../src/medarchive/templates/analytics_storage_v5.html#L44) | `table dashboard-table` |
| F024 | [base.html:28](../../../src/medarchive/templates/base.html#L28) | `POST /logout · ` |
| N003 | [base.html:35](../../../src/medarchive/templates/base.html#L35) | `nav Разделы системы` |
| S004 | [box_history.html:1](../../../src/medarchive/templates/components/box_history.html#L1) | `details ` |
| T018 | [box_history.html:2](../../../src/medarchive/templates/components/box_history.html#L2) | `table data` |
| F025 | [branch_lookup.html:4](../../../src/medarchive/templates/components/branch_lookup.html#L4) | `POST /packing/add-existing · command_id~, box_id~, card_id~` |
| F026 | [packing_matches.html:3](../../../src/medarchive/templates/components/packing_matches.html#L3) | `POST {{ action }} · command_id~, box_id~, card_id~` |
| F027 | [packing_scan.html:1](../../../src/medarchive/templates/components/packing_scan.html#L1) | `POST /packing/resolve-qr · box_id~, qr_payload*` |
| S005 | [presentation.html:40](../../../src/medarchive/templates/components/presentation.html#L40) | `details ` |
| T019 | [presentation.html:43](../../../src/medarchive/templates/components/presentation.html#L43) | `table data` |
| N004 | [shipment_register.html:1](../../../src/medarchive/templates/components/shipment_register.html#L1) | `nav Реестры отправлений` |
| F028 | [shipment_register.html:7](../../../src/medarchive/templates/components/shipment_register.html#L7) | `GET {{ register_path }}{{ register_anchor }} · direction~, register~, status, created_from, created_to` |
| T020 | [shipment_register.html:25](../../../src/medarchive/templates/components/shipment_register.html#L25) | `table data shipment-table` |
| N005 | [workspace_actions.html:2](../../../src/medarchive/templates/components/workspace_actions.html#L2) | `nav {{ label }}` |
| F029 | [login.html:23](../../../src/medarchive/templates/login.html#L23) | `POST /login · username*, password*` |
| F030 | [password_change.html:4](../../../src/medarchive/templates/password_change.html#L4) | `POST /password/change · command_id~, current_password*, new_password*` |
| F031 | [password_change.html:9](../../../src/medarchive/templates/password_change.html#L9) | `POST /logout · ` |
| T021 | [postgresql_analytics.html:10](../../../src/medarchive/templates/postgresql_analytics.html#L10) | `table dashboard-table` |
| F032 | [postgresql_analytics.html:19](../../../src/medarchive/templates/postgresql_analytics.html#L19) | `GET /analytics · queue~, days, route` |
| N006 | [postgresql_box_label.html:11](../../../src/medarchive/templates/postgresql_box_label.html#L11) | `nav ` |
| T022 | [postgresql_box_label.html:19](../../../src/medarchive/templates/postgresql_box_label.html#L19) | `table ` |
| T023 | [postgresql_branch_receive.html:24](../../../src/medarchive/templates/postgresql_branch_receive.html#L24) | `table data operation-data-table receipt-table` |
| S006 | [postgresql_branch_receive.html:33](../../../src/medarchive/templates/postgresql_branch_receive.html#L33) | `details manifest-details` |
| F033 | [postgresql_branch_receive.html:53](../../../src/medarchive/templates/postgresql_branch_receive.html#L53) | `POST /branch/receive/confirm · shipment_id~, confirmed*` |
| S007 | [postgresql_branch_receive.html:97](../../../src/medarchive/templates/postgresql_branch_receive.html#L97) | `details manifest-details incident-manifest` |
| F034 | [postgresql_branch_receive.html:114](../../../src/medarchive/templates/postgresql_branch_receive.html#L114) | `POST /branch/receive/resolve · shipment_id~, resolution_note*, confirmed*` |
| F035 | [postgresql_card_correct.html:6](../../../src/medarchive/templates/postgresql_card_correct.html#L6) | `POST /cards/{{ card.id }}/correct · command_id~, full_name*, birth_date*, reason*` |
| F036 | [postgresql_central_custody.html:12](../../../src/medarchive/templates/postgresql_central_custody.html#L12) | `GET /central/custody · mode` |
| T024 | [postgresql_central_custody.html:13](../../../src/medarchive/templates/postgresql_central_custody.html#L13) | `table ` |
| F037 | [postgresql_central_custody.html:31](../../../src/medarchive/templates/postgresql_central_custody.html#L31) | `POST /central/custody/mark · command_id~, selected_card~, custody_status*, organization~, comment*` |
| D003 | [postgresql_central_custody.html:38](../../../src/medarchive/templates/postgresql_central_custody.html#L38) | `dialog co-return-dialog` |
| F038 | [postgresql_central_custody.html:38](../../../src/medarchive/templates/postgresql_central_custody.html#L38) | `POST /central/custody/return · command_id~, selected_card~, card_id~, comment*` |
| F039 | [postgresql_central_packing.html:10](../../../src/medarchive/templates/postgresql_central_packing.html#L10) | `POST /central/packing/new-box · command_id~` |
| F040 | [postgresql_central_packing.html:13](../../../src/medarchive/templates/postgresql_central_packing.html#L13) | `POST /central/packing/write-off-box · command_id~, box_id~` |
| F041 | [postgresql_central_packing.html:15](../../../src/medarchive/templates/postgresql_central_packing.html#L15) | `POST /central/transfer/draft · command_id~, to_location_id~, box_id, courier_id*` |
| F042 | [postgresql_central_packing.html:29](../../../src/medarchive/templates/postgresql_central_packing.html#L29) | `POST /central/packing/add-card · command_id~, box_id~, card_id~` |
| F043 | [postgresql_central_packing.html:32](../../../src/medarchive/templates/postgresql_central_packing.html#L32) | `POST /central/packing/remove-card · command_id~, box_id~, card_id~` |
| T025 | [postgresql_central_receive.html:24](../../../src/medarchive/templates/postgresql_central_receive.html#L24) | `table data operation-data-table receipt-table` |
| S008 | [postgresql_central_receive.html:33](../../../src/medarchive/templates/postgresql_central_receive.html#L33) | `details manifest-details` |
| F044 | [postgresql_central_receive.html:53](../../../src/medarchive/templates/postgresql_central_receive.html#L53) | `POST /central/receive/confirm · shipment_id~, confirmed*` |
| S009 | [postgresql_central_receive.html:97](../../../src/medarchive/templates/postgresql_central_receive.html#L97) | `details manifest-details incident-manifest` |
| F045 | [postgresql_central_receive.html:114](../../../src/medarchive/templates/postgresql_central_receive.html#L114) | `POST /central/receive/resolve · shipment_id~, resolution_note*, confirmed*` |
| F046 | [postgresql_central_requests.html:23](../../../src/medarchive/templates/postgresql_central_requests.html#L23) | `GET /requests/new · query` |
| F047 | [postgresql_central_requests.html:46](../../../src/medarchive/templates/postgresql_central_requests.html#L46) | `POST /requests/create · card_ids` |
| T026 | [postgresql_central_requests.html:48](../../../src/medarchive/templates/postgresql_central_requests.html#L48) | `table data central-request-table` |
| F048 | [postgresql_central_transfer.html:23](../../../src/medarchive/templates/postgresql_central_transfer.html#L23) | `POST /central/transfer/draft · command_id~, box_id, to_location_id*, courier_id*` |
| S010 | [postgresql_central_transfer.html:78](../../../src/medarchive/templates/postgresql_central_transfer.html#L78) | `details ` |
| F049 | [postgresql_central_transfer.html:80](../../../src/medarchive/templates/postgresql_central_transfer.html#L80) | `POST /central/transfer/draft/{{ draft.id }}/edit · command_id~, box_id, box_id, courier_id*` |
| F050 | [postgresql_central_transfer.html:101](../../../src/medarchive/templates/postgresql_central_transfer.html#L101) | `POST /central/transfer/draft/{{ draft.id }}/handover · command_id~` |
| F051 | [postgresql_central_transfer.html:105](../../../src/medarchive/templates/postgresql_central_transfer.html#L105) | `POST /central/transfer/draft/{{ draft.id }}/cancel · command_id~` |
| N007 | [postgresql_grouped_archive.html:16](../../../src/medarchive/templates/postgresql_grouped_archive.html#L16) | `nav Реестры заявок` |
| D004 | [postgresql_grouped_archive.html:42](../../../src/medarchive/templates/postgresql_grouped_archive.html#L42) | `dialog missing-{{ item.id }}` |
| F052 | [postgresql_grouped_archive.html:43](../../../src/medarchive/templates/postgresql_grouped_archive.html#L43) | `POST /requests/archive/grouped/not-found · command_id~` |
| D005 | [postgresql_grouped_archive.html:45](../../../src/medarchive/templates/postgresql_grouped_archive.html#L45) | `dialog remove-{{ item.id }}` |
| F053 | [postgresql_grouped_archive.html:45](../../../src/medarchive/templates/postgresql_grouped_archive.html#L45) | `POST /requests/archive/grouped/remove · command_id~, comment` |
| D006 | [postgresql_grouped_archive.html:48](../../../src/medarchive/templates/postgresql_grouped_archive.html#L48) | `dialog restore-{{ item.id }}` |
| F054 | [postgresql_grouped_archive.html:48](../../../src/medarchive/templates/postgresql_grouped_archive.html#L48) | `POST /requests/archive/grouped/restore · command_id~` |
| F055 | [postgresql_grouped_archive.html:57](../../../src/medarchive/templates/postgresql_grouped_archive.html#L57) | `POST /requests/archive/grouped/start · command_id~` |
| F056 | [postgresql_grouped_archive.html:62](../../../src/medarchive/templates/postgresql_grouped_archive.html#L62) | `POST /requests/archive/grouped/new-box · command_id~` |
| D007 | [postgresql_grouped_archive.html:66](../../../src/medarchive/templates/postgresql_grouped_archive.html#L66) | `dialog draft-dialog` |
| F057 | [postgresql_grouped_archive.html:66](../../../src/medarchive/templates/postgresql_grouped_archive.html#L66) | `POST /requests/archive/grouped/draft · issue_{{ item.id }}*, command_id~` |
| F058 | [postgresql_grouped_archive.html:76](../../../src/medarchive/templates/postgresql_grouped_archive.html#L76) | `POST /requests/archive/grouped/complete-empty · command_id~` |
| F059 | [postgresql_grouped_archive.html:80](../../../src/medarchive/templates/postgresql_grouped_archive.html#L80) | `POST /requests/archive/grouped/handover · command_id~` |
| D008 | [postgresql_grouped_archive.html:84](../../../src/medarchive/templates/postgresql_grouped_archive.html#L84) | `dialog cancel-dialog` |
| F060 | [postgresql_grouped_archive.html:84](../../../src/medarchive/templates/postgresql_grouped_archive.html#L84) | `POST /requests/archive/grouped/cancel · command_id~, reason*` |
| T027 | [postgresql_grouped_archive.html:107](../../../src/medarchive/templates/postgresql_grouped_archive.html#L107) | `table ` |
| F061 | [postgresql_grouped_central.html:9](../../../src/medarchive/templates/postgresql_grouped_central.html#L9) | `POST /requests/grouped/edit · request_id~, command_id~, card_ids~, card_ids~` |
| F062 | [postgresql_grouped_central.html:23](../../../src/medarchive/templates/postgresql_grouped_central.html#L23) | `POST /requests/grouped/create · command_id~` |
| F063 | [postgresql_grouped_central.html:24](../../../src/medarchive/templates/postgresql_grouped_central.html#L24) | `GET /requests/grouped · period_from, period_to, mode` |
| T028 | [postgresql_grouped_central.html:30](../../../src/medarchive/templates/postgresql_grouped_central.html#L30) | `table ` |
| F064 | [postgresql_grouped_central.html:42](../../../src/medarchive/templates/postgresql_grouped_central.html#L42) | `GET /requests/grouped · selected_request~, query` |
| T029 | [postgresql_grouped_central.html:54](../../../src/medarchive/templates/postgresql_grouped_central.html#L54) | `table ` |
| F065 | [postgresql_grouped_central.html:59](../../../src/medarchive/templates/postgresql_grouped_central.html#L59) | `POST /requests/grouped/submit · command_id~, request_id~` |
| F066 | [postgresql_grouped_central.html:60](../../../src/medarchive/templates/postgresql_grouped_central.html#L60) | `POST /requests/grouped/cancel · command_id~, request_id~` |
| F067 | [postgresql_grouped_receive.html:9](../../../src/medarchive/templates/postgresql_grouped_receive.html#L9) | `GET /central/receive/grouped · period_from, period_to, mode` |
| T030 | [postgresql_grouped_receive.html:14](../../../src/medarchive/templates/postgresql_grouped_receive.html#L14) | `table ` |
| T031 | [postgresql_history.html:27](../../../src/medarchive/templates/postgresql_history.html#L27) | `table data history-table` |
| N008 | [postgresql_history.html:64](../../../src/medarchive/templates/postgresql_history.html#L64) | `nav Страницы журнала` |
| F068 | [postgresql_packing.html:10](../../../src/medarchive/templates/postgresql_packing.html#L10) | `POST /packing/new-box · packing_mode, service_year*, command_id~` |
| F069 | [postgresql_packing.html:20](../../../src/medarchive/templates/postgresql_packing.html#L20) | `POST /packing/write-off-box · command_id~, box_id~` |
| S011 | [postgresql_packing.html:25](../../../src/medarchive/templates/postgresql_packing.html#L25) | `details ` |
| F070 | [postgresql_packing.html:26](../../../src/medarchive/templates/postgresql_packing.html#L26) | `POST /packing/year · command_id~, box_id~, service_year*, reason*` |
| F071 | [postgresql_packing.html:37](../../../src/medarchive/templates/postgresql_packing.html#L37) | `POST /packing/scan-card · command_id~, box_id~, qr_payload*` |
| F072 | [postgresql_packing.html:45](../../../src/medarchive/templates/postgresql_packing.html#L45) | `POST /packing/lookup · box_id~, query` |
| F073 | [postgresql_packing.html:50](../../../src/medarchive/templates/postgresql_packing.html#L50) | `POST /packing/manual-card · command_id~, box_id~, card_number*, full_name*, birth_date*, phone` |
| F074 | [postgresql_packing.html:55](../../../src/medarchive/templates/postgresql_packing.html#L55) | `POST /packing/manual-card · command_id~, box_id~, {{ key }}~, confirmed~` |
| F075 | [postgresql_packing.html:59](../../../src/medarchive/templates/postgresql_packing.html#L59) | `POST /packing/remove-card · command_id~, box_id~, card_id~` |
| F076 | [postgresql_placement.html:13](../../../src/medarchive/templates/postgresql_placement.html#L13) | `POST /placement/new-internal-box · command_id~` |
| F077 | [postgresql_placement.html:41](../../../src/medarchive/templates/postgresql_placement.html#L41) | `POST /placement/batch-boxes · command_id~, operation~, shelf_id*` |
| F078 | [postgresql_placement.html:54](../../../src/medarchive/templates/postgresql_placement.html#L54) | `POST /placement/remove-card-from-box · command_id~, box_id~, card_id~` |
| F079 | [postgresql_placement.html:60](../../../src/medarchive/templates/postgresql_placement.html#L60) | `POST /placement/write-off-box · command_id~, box_id~` |
| F080 | [postgresql_placement.html:65](../../../src/medarchive/templates/postgresql_placement.html#L65) | `POST /placement/add-card · command_id~, box_id~, card_id*` |
| F081 | [postgresql_placement.html:68](../../../src/medarchive/templates/postgresql_placement.html#L68) | `POST /placement/box · command_id~, box_id~, shelf_id*` |
| T032 | [postgresql_placement.html:83](../../../src/medarchive/templates/postgresql_placement.html#L83) | `table data operation-data-table placement-table` |
| F082 | [postgresql_placement.html:84](../../../src/medarchive/templates/postgresql_placement.html#L84) | `POST /placement/card · card_id~, shelf_id*` |
| F083 | [postgresql_placement.html:86](../../../src/medarchive/templates/postgresql_placement.html#L86) | `POST /placement/new-internal-box · command_id~` |
| F084 | [postgresql_placement.html:96](../../../src/medarchive/templates/postgresql_placement.html#L96) | `POST /placement/batch-boxes · command_id~, operation~, shelf_id*` |
| T033 | [postgresql_placement.html:97](../../../src/medarchive/templates/postgresql_placement.html#L97) | `table data operation-data-table` |
| F085 | [postgresql_placement.html:97](../../../src/medarchive/templates/postgresql_placement.html#L97) | `POST /placement/move-box · command_id~, box_id~, shelf_id*` |
| S012 | [postgresql_placement.html:98](../../../src/medarchive/templates/postgresql_placement.html#L98) | `details ` |
| F086 | [postgresql_placement.html:98](../../../src/medarchive/templates/postgresql_placement.html#L98) | `POST /placement/correct-box · command_id~, box_id~, shelf_id*, reason_code*` |
| F087 | [postgresql_placement.html:98](../../../src/medarchive/templates/postgresql_placement.html#L98) | `POST /placement/remove-box · command_id~, box_id~` |
| T034 | [postgresql_placement.html:106](../../../src/medarchive/templates/postgresql_placement.html#L106) | `table data operation-data-table` |
| F088 | [postgresql_placement.html:106](../../../src/medarchive/templates/postgresql_placement.html#L106) | `POST /placement/remove-card · card_id~` |
| F089 | [postgresql_placement.html:112](../../../src/medarchive/templates/postgresql_placement.html#L112) | `POST /placement/add-card · command_id~, box_id~, card_id*` |
| F090 | [postgresql_placement.html:124](../../../src/medarchive/templates/postgresql_placement.html#L124) | `POST /placement/repack · command_id~, source_box_id~, card_ids, target_box_id` |
| N009 | [postgresql_receive.html:11](../../../src/medarchive/templates/postgresql_receive.html#L11) | `nav Реестр приёмки` |
| F091 | [postgresql_receive.html:17](../../../src/medarchive/templates/postgresql_receive.html#L17) | `GET /receive · mode~, created_from, created_to` |
| S013 | [postgresql_receive_detail.html:22](../../../src/medarchive/templates/postgresql_receive_detail.html#L22) | `details ` |
| F092 | [postgresql_receive_detail.html:30](../../../src/medarchive/templates/postgresql_receive_detail.html#L30) | `POST /receive/discrepancy/resolve · command_id~, shipment_id~, discrepancy_id~` |
| F093 | [postgresql_receive_detail.html:33](../../../src/medarchive/templates/postgresql_receive_detail.html#L33) | `POST /receive/box · command_id~, shipment_id~, box_id~, actual_count*, composition_mismatch` |
| F094 | [postgresql_receive_detail.html:41](../../../src/medarchive/templates/postgresql_receive_detail.html#L41) | `POST /receive/discrepancy · command_id~, shipment_id~, box_id~, kind~` |
| F095 | [postgresql_receive_detail.html:58](../../../src/medarchive/templates/postgresql_receive_detail.html#L58) | `POST /receive/discrepancy/resolve · command_id~, shipment_id~, discrepancy_id~` |
| D009 | [postgresql_receive_detail.html:67](../../../src/medarchive/templates/postgresql_receive_detail.html#L67) | `dialog extra-box-dialog` |
| F096 | [postgresql_receive_detail.html:68](../../../src/medarchive/templates/postgresql_receive_detail.html#L68) | `POST /receive/discrepancy · command_id~, shipment_id~, kind~, box_number*` |
| T035 | [postgresql_requests.html:30](../../../src/medarchive/templates/postgresql_requests.html#L30) | `table data archive-request-table` |
| F097 | [postgresql_requests.html:74](../../../src/medarchive/templates/postgresql_requests.html#L74) | `POST /requests/unpack-card · box_id~, card_id~` |
| F098 | [postgresql_requests.html:82](../../../src/medarchive/templates/postgresql_requests.html#L82) | `POST /placement/remove-card · card_id~` |
| F099 | [postgresql_requests.html:97](../../../src/medarchive/templates/postgresql_requests.html#L97) | `POST /requests/fulfill · courier_id*` |
| F100 | [postgresql_requests.html:127](../../../src/medarchive/templates/postgresql_requests.html#L127) | `POST /requests/not-found · request_id~, note*` |
| S014 | [postgresql_shipment_detail.html:11](../../../src/medarchive/templates/postgresql_shipment_detail.html#L11) | `details ` |
| F101 | [postgresql_shipment_detail.html:15](../../../src/medarchive/templates/postgresql_shipment_detail.html#L15) | `POST /central/transfer/draft/{{ shipment.id }}/handover · command_id~, return_to_detail~` |
| F102 | [postgresql_shipment_detail.html:16](../../../src/medarchive/templates/postgresql_shipment_detail.html#L16) | `POST /central/transfer/draft/{{ shipment.id }}/cancel · command_id~, return_to_detail~` |
| S015 | [postgresql_shipment_detail.html:75](../../../src/medarchive/templates/postgresql_shipment_detail.html#L75) | `details ` |
| F103 | [postgresql_shipment_detail.html:76](../../../src/medarchive/templates/postgresql_shipment_detail.html#L76) | `POST /shipments/{{ shipment.id }}/correct-receipt · command_id~, original_event_id~, box_id~, reason_code*` |
| N010 | [postgresql_shipments.html:5](../../../src/medarchive/templates/postgresql_shipments.html#L5) | `nav Реестр отправлений` |
| F104 | [postgresql_shipments.html:6](../../../src/medarchive/templates/postgresql_shipments.html#L6) | `GET /shipments · register~, created_from, created_to` |
| F105 | [postgresql_shipments.html:13](../../../src/medarchive/templates/postgresql_shipments.html#L13) | `GET /shipments · created_from, created_to, status` |
| T036 | [postgresql_shipments.html:20](../../../src/medarchive/templates/postgresql_shipments.html#L20) | `table ` |
| N011 | [postgresql_storage.html:9](../../../src/medarchive/templates/postgresql_storage.html#L9) | `nav Хранение коробок` |
| N012 | [postgresql_storage.html:16](../../../src/medarchive/templates/postgresql_storage.html#L16) | `nav Вид загрузки` |
| F106 | [postgresql_storage.html:45](../../../src/medarchive/templates/postgresql_storage.html#L45) | `GET /storage/occupancy · view~, section, shelf, placement, number` |
| T037 | [postgresql_storage.html:51](../../../src/medarchive/templates/postgresql_storage.html#L51) | `table report-table` |
| N013 | [postgresql_storage.html:59](../../../src/medarchive/templates/postgresql_storage.html#L59) | `nav Вид реестра` |
| F107 | [postgresql_storage.html:64](../../../src/medarchive/templates/postgresql_storage.html#L64) | `GET {{ path }} · view~, section, shelf, number, placement, sort` |
| T038 | [postgresql_storage.html:92](../../../src/medarchive/templates/postgresql_storage.html#L92) | `table dashboard-table` |
| F108 | [postgresql_storage.html:107](../../../src/medarchive/templates/postgresql_storage.html#L107) | `POST /placement/write-off-box · command_id~, box_id~, return_storage~` |
| F109 | [postgresql_storage.html:109](../../../src/medarchive/templates/postgresql_storage.html#L109) | `POST /placement/remove-box · command_id~, box_id~, return_storage~` |
| D010 | [postgresql_storage.html:111](../../../src/medarchive/templates/postgresql_storage.html#L111) | `dialog place-dialog` |
| F110 | [postgresql_storage.html:112](../../../src/medarchive/templates/postgresql_storage.html#L112) | `POST {{ '/placement/move-box' if detail.box.shelf_name else '/placement/box' }} · command_id~, box_id~, return_storage~, shelf_id*` |
| T039 | [postgresql_storage.html:119](../../../src/medarchive/templates/postgresql_storage.html#L119) | `table report-table` |
| D011 | [postgresql_storage.html:125](../../../src/medarchive/templates/postgresql_storage.html#L125) | `dialog repack-dialog` |
| F111 | [postgresql_storage.html:126](../../../src/medarchive/templates/postgresql_storage.html#L126) | `POST /placement/repack · command_id~, source_box_id~, return_storage~, card_ids, target_box_id` |
| S016 | [postgresql_storage.html:134](../../../src/medarchive/templates/postgresql_storage.html#L134) | `details archive-v14-sub` |
| F112 | [postgresql_transfer.html:11](../../../src/medarchive/templates/postgresql_transfer.html#L11) | `POST /transfer/drafts · command_id~, to_location_id~, to_location_id*, —, box_id~, box_courier, batch-courier` |
| F113 | [postgresql_transfer.html:25](../../../src/medarchive/templates/postgresql_transfer.html#L25) | `POST /transfer/draft · command_id~, box_id, to_location_id*, courier_id*` |
| F114 | [postgresql_transfer.html:69](../../../src/medarchive/templates/postgresql_transfer.html#L69) | `POST /transfer/draft/{{ draft.id }}/cancel · command_id~` |
| F115 | [postgresql_transfer.html:70](../../../src/medarchive/templates/postgresql_transfer.html#L70) | `POST /transfer/draft/{{ draft.id }}/handover · command_id~` |
| F116 | [postgresql_transfer.html:71](../../../src/medarchive/templates/postgresql_transfer.html#L71) | `POST /transfer/draft/{{ draft.id }}/edit · command_id~, box_id, box_id, courier_id*` |
| F117 | [postgresql_writeoff.html:10](../../../src/medarchive/templates/postgresql_writeoff.html#L10) | `GET /writeoff · query*` |
| F118 | [postgresql_writeoff.html:13](../../../src/medarchive/templates/postgresql_writeoff.html#L13) | `POST /writeoff/submit · command_id~, card_id~, reason_code*, comment, rejection_resolved*` |
| F119 | [postgresql_writeoff.html:31](../../../src/medarchive/templates/postgresql_writeoff.html#L31) | `POST /writeoff/start · command_id~, request_id~` |
| F120 | [postgresql_writeoff.html:35](../../../src/medarchive/templates/postgresql_writeoff.html#L35) | `POST /writeoff/execute · command_id~, request_id~` |
| F121 | [postgresql_writeoff.html:37](../../../src/medarchive/templates/postgresql_writeoff.html#L37) | `POST /writeoff/reject · command_id~, request_id~, reason_code*, comment` |
| F122 | [postgresql_writeoff.html:41](../../../src/medarchive/templates/postgresql_writeoff.html#L41) | `POST /writeoff/cancel · command_id~, request_id~, reason*` |
| F123 | [search.html:12](../../../src/medarchive/templates/search.html#L12) | `GET /search · query` |

## Браузерные диалоги приложения

| Вызов | Исходник | Контекст |
|---|---|---|
| confirm | [backup.html:29](../../../src/medarchive/templates/admin/backup.html#L29) | архивный шаблон · 'Восстановить базу данных из выбранного файла? Текущие данные будут заменены.' |
| confirm | [branches.html:25](../../../src/medarchive/templates/admin/branches.html#L25) | архивный шаблон · 'Удалить филиал «{{ b.name }}»?' |
| confirm | [couriers.html:25](../../../src/medarchive/templates/admin/couriers.html#L25) | архивный шаблон · 'Удалить курьера «{{ c.name }}»?' |
| confirm | [incidents.html:31](../../../src/medarchive/templates/admin/incidents.html#L31) | архивный шаблон · 'Вернуть все карты из коробки {{ box.box_number }} в филиал?' |
| confirm | [incidents.html:36](../../../src/medarchive/templates/admin/incidents.html#L36) | архивный шаблон · 'Считать карты из коробки {{ box.box_number }} утерянными (статус не меняется |
| confirm | [postgresql_shelves.html:14](../../../src/medarchive/templates/admin/postgresql_shelves.html#L14) | 0069 · 'Изменить статус секции?' |
| confirm | [sections.html:36](../../../src/medarchive/templates/admin/sections.html#L36) | архивный шаблон · 'Удалить секцию «{{ s.name }}» со всеми полками?' |
| confirm | [sections.html:55](../../../src/medarchive/templates/admin/sections.html#L55) | архивный шаблон · 'Удалить полку «{{ sh.name }}»?' |
| confirm | [users.html:56](../../../src/medarchive/templates/admin/users.html#L56) | архивный шаблон · 'Удалить пользователя «{{ u.username }}»?' |
| confirm | [postgresql_packing.html:20](../../../src/medarchive/templates/postgresql_packing.html#L20) | 0069 · 'Списать пустую коробку?' |
| confirm | [postgresql_packing.html:59](../../../src/medarchive/templates/postgresql_packing.html#L59) | 0069 · 'Убрать карту из коробки? Карта останется в системе.' |
| confirm | [postgresql_placement.html:60](../../../src/medarchive/templates/postgresql_placement.html#L60) | 0069 · 'Списать пустую коробку? Повторное использование будет запрещено.' |
| alert | [postgresql_storage.html:126](../../../src/medarchive/templates/postgresql_storage.html#L126) | 0069 · 'Выберите хотя бы одну карту' |
| confirm | [postgresql_transfer.html:69](../../../src/medarchive/templates/postgresql_transfer.html#L69) | 0069 · 'Отменить черновик? Коробки снова будут доступны.' |
| confirm | [postgresql_transfer.html:70](../../../src/medarchive/templates/postgresql_transfer.html#L70) | 0069 · 'Подтвердить фактическую передачу коробок курьеру?' |
