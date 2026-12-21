"""P07-06C. Run explicitly on a disposable migrated PostgreSQL database."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import os
from pathlib import Path

import asyncpg
import pytest
from playwright.sync_api import expect
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_writeoff import PostgreSQLCardWriteoffRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.q39_workspaces import workspaces
from tests.test_postgresql_ui_browser_workspaces import (
    DATABASE_URL, PASSWORD, _login, postgres_browser_server, postgres_chromium,
)


@pytest.fixture
async def examples(workspaces):
    url, suffix, initial, placed = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine) as db:
            ids = {role: await db.scalar(text("select id from users where username=:name"),
                                         {"name": f"browser-{role}-{suffix}"})
                   for role in ("branch", "admin", "archive", "central")}
            branch = await db.scalar(text("select branch_id from users where id=:id"), {"id": ids["branch"]})
            permissions = PostgreSQLAdminService(db)
            for role, code in [("branch", "card_correct"), ("archive", "card_writeoff_execute")]:
                await permissions.set_permission(ids[role], code=code, enabled=True, actor_id=ids["admin"])
            shipment = PostgreSQLShipmentWorkflow(db)
            boxes, cards = {}, {}
            for role, kind in [("central", "central_office"), ("archive", "archive"), ("branch", "branch")]:
                loc = await db.scalar(text("""
                    select id from locations where kind=:kind and is_active
                    and (kind!='branch' or branch_id=:branch)
                """), {"kind": kind, "branch": branch})
                boxes[role] = str((await shipment.create_box(location_id=loc, actor_id=ids[role])).id)
                # Synthetic unboxed stock, as in the resolve-qr integration fixture.
                for year in ((2020, 2021, 2022) if role == "central" else (2021, 2022)):
                    card = Card(service_year=year, card_number=role + suffix, full_name="Синтетика " + suffix,
                                date_of_birth=date(1980, 1, 1), origin_branch_id=branch, current_location_id=loc)
                    db.add(card)
                    await db.flush()
                    cards[role, year] = card.id
            workflow = PostgreSQLCardWriteoffRequests(db)
            rid = await workflow.submit(actor_id=ids["central"], card_id=cards["central", 2021],
                                        reason_code="damaged", comment="Повреждён переплёт")
            await workflow.start_processing(actor_id=ids["archive"], request_id=rid)
            await db.commit()
            return url, suffix, initial, placed, boxes, cards, str(rid), str(branch)
    finally:
        await engine.dispose()


def read(sql, *args):
    """Observe committed state independently of the browser and the fixture."""
    async def query():
        conn = await asyncpg.connect(DATABASE_URL.replace("+asyncpg", ""))
        try:
            return tuple(await conn.fetchrow(sql, *args))
        finally:
            await conn.close()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, query()).result()


@pytest.fixture
def ui(examples, postgres_chromium, tmp_path):
    url, suffix, *_ = examples
    out = Path(os.getenv("MEDARCHIVE_INTERACTION_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    failures, pages = [], []

    def open_as(role):
        page = postgres_chromium.new_page(viewport={"width": 1280, "height": 800})
        pages.append(page)
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.on("dialog", lambda dialog: (failures.append(dialog.type), dialog.dismiss()))
        _login(page, url, f"browser-{role}-{suffix}")
        return page

    yield open_as, out
    for page in pages:
        page.close()
    assert not failures


def test_search_correction_and_access(examples, ui):
    url, suffix, initial, *_ = examples
    open_as, out = ui
    page = open_as("branch")
    page.goto(url + "/packing?box_id=" + initial)
    page.click("[data-branch-toggle=manual-panel]")
    page.fill("#manual-number", "123")
    page.fill("#manual-name", "Не стирать")
    for _ in range(4):
        page.keyboard.press("Shift+Tab")
    expect(page.locator("#qr_payload")).to_be_focused()
    for _ in range(4):
        page.keyboard.press("Tab")
    expect(page.locator("#manual-name")).to_be_focused()
    expect(page.locator("#manual-name")).to_have_value("Не стирать")
    expect(page.locator("#manual-number")).to_have_value("123")
    page.screenshot(path=out / "manual.png")
    page.click("#manual-clear")
    expect(page.locator("#manual-number")).to_be_focused()
    expect(page.locator("#manual-name")).to_have_value("")
    expect(page.locator("#manual-number")).to_have_value("")
    page.fill("#qr_payload", "[]")
    page.press("#qr_payload", "Enter")
    expect(page.get_by_role("alert")).to_contain_text("отсканируйте его ещё раз")
    expect(page.get_by_role("alert")).not_to_contain_text("JSON")
    page.goto(url + "/search")
    q = page.locator("#search-q")
    results = page.locator("#search-results")
    correct = results.locator('a[href$="/correct"]').first
    pattern = "**/search/results*"
    for failure in ("abort", "500"):
        q.fill("Пациент")
        expect(correct).to_be_visible()
        page.route(pattern, lambda route: route.abort() if failure == "abort" else route.fulfill(status=500), times=1)
        q.fill("Нет совпадений")
        expect(results.locator("a")).to_have_count(0)
        expect(results).to_have_attribute("aria-busy", "true")
        expect(results.get_by_role("alert")).to_be_visible()
        expect(results.locator("a")).to_have_count(0)
        page.screenshot(path=out / "search-error.png")
        results.get_by_role("button", name="Повторить").click()
        expect(page.locator("#state-noresults")).to_be_visible()

    # Model a transport that acknowledges abort but still delivers the late body.
    # This exercises the response guard independently of HTMX's replace policy.
    page.evaluate("""() => {
        const original = XMLHttpRequest.prototype.abort;
        XMLHttpRequest.prototype.abort = function () {
            XMLHttpRequest.prototype.abort = original;
            this.dispatchEvent(new ProgressEvent('abort'));
        };
        document.addEventListener('htmx:beforeSwap', e => {
            if (e.detail.xhr.responseText.includes('/wrong')) window.lateResponse = true;
        });
    }""")
    held = []
    page.route(pattern, lambda route: held.append(route), times=1)
    with page.expect_request(pattern):
        q.fill("Пациент")
    expect(results).to_contain_text("Идёт поиск")
    q.fill("Синтетика")
    expect(correct).to_be_visible()
    held[0].fulfill(status=200, body='<a href="/wrong">Старый ответ</a>')
    page.wait_for_function("window.lateResponse === true")
    expect(results).not_to_contain_text("Старый ответ")
    expect(results).to_contain_text(suffix)
    q.press("Escape")
    expect(page.locator("#state-empty")).to_be_visible()
    q.fill("Пациент")
    correct.click()
    before = read("select full_name from cards where card_number=$1", suffix)
    name = page.locator('[name=full_name]')
    reason = page.locator('[name=reason]')
    name.fill("Синтетика Обновление")
    reason.fill("   ")
    page.click('form[action$="/correct"] button')
    expect(reason).to_be_focused()
    expect(name).to_have_value("Синтетика Обновление")
    expect(page.get_by_role("alert")).to_have_count(1)
    assert "?" not in page.url
    assert read("select full_name from cards where card_number=$1", suffix) == before
    page.screenshot(path=out / "correction.png")
    reason.fill("Проверено")
    page.click('form[action$="/correct"] button')
    expect(page.locator(".flash-success")).to_be_visible()
    assert read("select full_name from cards where card_number=$1", suffix) == ("Синтетика Обновление",)

    page.goto(url + "/password/change")
    page.fill("[name=current_password]", "wrong")
    page.fill("[name=new_password]", "not-retained")
    with page.expect_navigation() as response:
        page.click('form[action="/password/change"] button')
    assert response.value.status == 403
    expect(page.locator("[name=current_password]")).to_be_focused()
    for field in page.locator("[type=password]").all():
        expect(field).to_have_value("")
    assert "not-retained" not in page.content()
    assert page.goto(url + "/admin/users").status == 403
    expect(page.get_by_role("link", name="Войти")).to_be_visible()
    assert "browser-admin" not in page.content()
    page.context.clear_cookies()
    page.goto(url + "/login")
    page.fill("#username", "browser-branch-" + suffix)
    page.fill("#password", "wrong")
    page.press("#password", "Enter")
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.locator("#username")).to_have_value("browser-branch-" + suffix)
    expect(page.locator("#password")).to_have_value("")
    for path, headers, mime in [
        ("/dashboard", {"Accept": "application/json"}, "application/json"),
        ("/api/admin/branches", {"Accept": "text/html"}, "application/json"),
        ("/search/results", {"HX-Request": "true"}, "text/html"),
    ]:
        response = page.request.get(url + path, headers=headers)
        assert response.status == 401 and mime in response.headers["content-type"]
        if mime == "application/json":
            assert response.json() == {"detail": "Not authenticated"}
        else:
            assert 'role="alert"' in response.text() and "<html" not in response.text()


def test_critical_transitions(examples, ui):
    url, suffix, _, _, _, cards, rid, _ = examples
    open_as, out = ui
    card = cards["central", 2021]
    archive = open_as("archive")
    admin = open_as("admin")
    denied = open_as("branch")

    def state():
        return read("""
            select status,
              (select count(*) from domain_events where aggregate_id=$1 and event_type='card.written_off'),
              (select count(*) from domain_events where aggregate_id=$1 and event_type='card.restored')
            from cards where id=$1
        """, card)

    def verify(page, form, basis, before, after, capture):
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        action = form.get_attribute("action")
        data = form.evaluate("f => Object.fromEntries(new FormData(f))")
        assert denied.request.post(url + action, form=data, max_redirects=0).status == 403
        command_id = data["command_id"]
        count = "select count(*) from command_ledger where command_id=$1"
        assert read(count, command_id) == (0,)
        trigger = form.locator("button")
        dialog = page.get_by_role("dialog")
        for key in ("Escape", "Enter"):
            trigger.press("Enter")
            expect(dialog.get_by_role("button", name="Отмена")).to_be_focused()
            writeoff = action == "/writeoff/execute"
            label = "Списать карту" if writeoff else "Восстановить карту"
            accept = dialog.get_by_role("button", name=label, exact=True)
            expect(accept).to_be_visible()
            assert accept.evaluate("b => b.classList.contains('btn-danger-ghost')") == writeoff
            for item in ("central" + suffix, "Синтетика " + suffix, "2021", "Browser Test Branch", basis):
                expect(dialog).to_contain_text(item)
            assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
            page.screenshot(path=out / capture)
            page.keyboard.press(key)
            expect(trigger).to_be_focused()
            expect(dialog).to_have_count(0)
            assert form.evaluate("f => Object.fromEntries(new FormData(f))") == data
            assert not posts and state() == before and read(count, command_id) == (0,)

        trigger.click()
        with page.expect_navigation():
            form.evaluate("""form => {
                const trigger = form.querySelector('button');
                const accept = document.querySelector('dialog[open] .co-actions button:last-child');
                accept.click();
                accept.click();
                trigger.click();
                form.requestSubmit();
                if (!form.matches('[aria-busy=true]')) throw Error('missing progress');
            }""")
        expect(page.locator(".flash-success")).to_be_visible()
        assert posts == [url + action] and state() == after
        replay = page.request.post(url + action, form=data, max_redirects=0)
        assert replay.status == 303 and "message=" in replay.headers["location"]
        assert state() == after and read(count, command_id) == (1,)
        (out / capture.replace(".png", ".json")).write_text(json.dumps({
            "action": action, "status_written_off_restored": [before, after],
            "ui_posts": len(posts), "replay_http": replay.status, "commands": read(count, command_id)[0],
        }, indent=2))

    archive.goto(url + "/writeoff")
    form = archive.locator('form[action="/writeoff/execute"]').filter(has=archive.locator(f'[value="{rid}"]'))
    verify(archive, form, "Порча · Повреждён переплёт", ("active", 0, 0), ("written_off", 1, 0), "writeoff.png")
    admin.goto(url + "/admin/card-restore")
    admin.fill("[name=query]", suffix)
    admin.press("[name=query]", "Enter")
    restore = admin.locator('form[action="/admin/card-restore"][method=post]')
    restore.locator("[name=reason]").fill("   ")
    with admin.expect_navigation():
        restore.evaluate("f => HTMLFormElement.prototype.submit.call(f)")
    expect(restore.get_by_role("alert")).to_have_count(1)
    expect(restore.locator("[name=reason]")).to_be_focused()
    restore.locator("[name=reason]").fill("Сверка с оригиналом")
    expect(restore.get_by_role("alert")).to_have_count(0)
    verify(admin, restore, "Сверка с оригиналом", ("written_off", 1, 0), ("active", 1, 1), "restore.png")


def cancel(page, button):
    posts = []

    def record(request):
        if request.method == "POST":
            posts.append(request.url)

    page.on("request", record)
    button.click()
    expect(page.get_by_role("dialog").get_by_role("button", name="Отмена")).to_be_focused()
    page.keyboard.press("Escape")
    expect(button).to_be_focused()
    page.remove_listener("request", record)
    assert not posts


def test_scan_and_dispatch(examples, ui):
    url, suffix, _, _, boxes, cards, *_ = examples
    open_as, out = ui

    def scan(page, role, path):
        box = boxes[role]
        page.goto(url + path + box)
        payload = json.dumps(dict(version=1, card_number=role + suffix, full_name="Синтетика " + suffix,
                                  birth_date="1980-01-01", phone="000"), ensure_ascii=False)
        field = page.locator("#scan-" + box)
        target = page.locator("#qr-matches-" + box)
        field.fill("bad")
        field.press("Enter")
        expect(target.get_by_role("alert")).to_contain_text("отсканируйте его ещё раз")
        expect(target.get_by_role("alert")).not_to_contain_text("JSON")
        expect(field).to_be_focused()
        expect(field).to_have_value("")
        if role == "central":
            page.screenshot(path=out / "scan-error.png")
        page.keyboard.insert_text(payload)
        page.keyboard.press("Enter")
        expect(target.locator("form")).to_have_count(2)
        expect(field).to_be_focused()
        assert read("select count(*) from box_card_memberships where box_id=$1", box) == (0,)
        if role == "central":
            page.screenshot(path=out / "scan-choice.png")
        return field, target

    for role, path in [("branch", "/packing?box_id="), ("central", "/central/packing?box_id=")]:
        page = open_as(role)
        if role == "branch":
            page.goto(url + "/packing")
            cancel(page, page.locator('form[action="/packing/write-off-box"] button:enabled').first)
        field, target = scan(page, role, path)
        with page.expect_navigation():
            target.locator("form").filter(has_text="2022").locator("button").click()
        expect(field).to_be_focused()
        expect(field).to_have_value("")
        expect(page.locator(".flash-success")).to_be_visible()
        assert read("select count(*), min(card_id::text) from box_card_memberships where box_id=$1",
                    boxes[role]) == (1, str(cards[role, 2022]))

        if role == "branch":
            cancel(page, page.locator('form[action="/packing/remove-card"] button'))

    archive_page = open_as("archive")
    box = boxes["archive"]
    archive_page.goto(url + "/placement?selected_box=" + box)
    expect(archive_page.locator('[name="qr_payload"]')).to_have_count(0)
    batch = archive_page.locator("#batch-place")
    choice = archive_page.locator('input[form="batch-place"]')
    expect(batch.locator("[data-box-count]")).to_have_text("Выбрано: 0")
    expect(batch.locator("button[type=submit]")).to_be_disabled()
    choice.check()
    expect(batch.locator("[data-box-count]")).to_have_text("Выбрано: 1")
    batch.locator("select").select_option(index=1)
    expect(batch.locator("button[type=submit]")).to_be_enabled()
    batch.locator("[data-clear-boxes]").click()
    expect(choice).not_to_be_checked()
    expect(batch.locator("[data-box-count]")).to_have_text("Выбрано: 0")
    expect(batch.locator("button[type=submit]")).to_be_disabled()
    cancel(archive_page, archive_page.locator('form[action="/placement/write-off-box"] button'))
    archive_page.get_by_role("link", name="К карточке коробки", exact=True).click()
    expect(archive_page).to_have_url(url + "/storage?box_id=" + box)
    expect(archive_page.locator('[name="qr_payload"], [data-lookup="scan"], [action$="/resolve-qr"]')).to_have_count(0)
    manual = archive_page.locator('form[action="/placement/add-card"]')
    select = manual.locator('select[name="card_id"]')
    for year in (2021, 2022):
        expect(select.locator(f'option[value="{cards["archive", year]}"]')).to_contain_text(str(year))
    select.select_option(str(cards["archive", 2022]))
    archive_page.screenshot(path=out / "archive-manual-choice.png", full_page=True)
    manual.get_by_role("button", name="Добавить карту").click()
    expect(archive_page.locator(".flash-success")).to_be_visible()
    assert read("select count(*), min(card_id::text) from box_card_memberships where box_id=$1",
                box) == (1, str(cards["archive", 2022]))
    archive_page.screenshot(path=out / "archive-manual-packing.png", full_page=True)

    page = open_as("central")
    box = boxes["central"]
    for origin in ("packing", "transfer"):
        page.goto(url + "/central/" + origin)
        form = page.locator('form[action="/central/transfer/draft"]')
        courier = form.locator("select[name=courier_id]")
        choice = courier.select_option(index=1)[0]
        dest = form.locator("[name=to_location_id]")
        expect(dest).to_have_attribute("type", "hidden")
        assert dest.input_value() and "Архив" in page.locator("main").inner_text()
        expect(form.locator("select")).to_have_count(1)
        if origin == "transfer":
            assert dest.input_value() == destination
            form.locator("button").click()
            expect(form.locator("input[type=checkbox]").first).to_be_focused()
            expect(form.get_by_role("alert")).to_have_count(1)
            assert page.url.endswith("/central/transfer")
        destination = dest.input_value()
        # Bypass client validation to exercise both server failure paths.
        with page.expect_navigation():
            form.evaluate("f => HTMLFormElement.prototype.submit.call(f)")
        expect(form.get_by_role("alert")).to_have_count(1)
        expect(form.locator("input[type=checkbox]").first).to_be_focused()
        expect(courier).to_have_value(choice)
        expect(dest).to_have_value(destination)
        expect(form.locator("[name=source]")).to_have_value(origin)
        assert read("""select count(*) from shipment_boxes sb join shipments s on s.id=sb.shipment_id
                       where sb.box_id=$1 and s.status='draft'""", box) == (0,)
        page.screenshot(path=out / f"dispatch-{origin}.png", full_page=True)
        form.locator(f'input[value="{box}"]').check()
        with page.expect_navigation():
            form.locator("button").click()
        assert "/shipments/" in page.url
        assert read("""select count(*) from shipment_boxes sb join shipments s on s.id=sb.shipment_id
                       where sb.box_id=$1 and s.status='draft'""", box) == (1,)
        if origin == "packing":
            shipment = page.url.split("?")[0].split("/")[-1]
            page.locator('form[action$="/cancel"] button').click()
            with page.expect_navigation():
                page.get_by_role("dialog").get_by_role("button", name="Подтвердить").click()
            assert read("select status from shipments where id=$1", shipment) == ("cancelled",)


def test_directory_and_placement(examples, ui):
    url, suffix, _, placed, _, cards, _, branch = examples
    open_as, out = ui
    page = open_as("admin")

    def conflict(field, status, capture):
        with page.expect_navigation() as response:
            page.locator("form.admin-v6-form button.btn-primary").click()
        assert response.value.status == status
        expect(page.get_by_role("alert")).to_have_count(1)
        expect(page.locator(field)).to_be_focused()
        expect(page.locator(field)).to_have_attribute("aria-describedby", "field-error")
        page.screenshot(path=out / capture)

    def save():
        with page.expect_navigation() as response:
            page.locator("form.admin-v6-form button.btn-primary").click()
        assert response.value.status == 200 and response.value.request.redirected_from
        expect(page.get_by_role("alert")).to_have_count(0)

    page.goto(url + "/admin/branches?create=true")
    page.fill("#branch-name", "Запасной " + suffix)
    page.fill("#branch-code", "B" + suffix)
    save()
    page.goto(url + "/admin/branches?selected=" + branch)
    page.fill("#branch-name", "Новое название " + suffix)
    page.fill("#branch-code", "B" + suffix)
    conflict("#branch-code", 409, "branch-conflict.png")
    expect(page.locator("#branch-name")).to_have_value("Новое название " + suffix)
    assert read("select name from branches where id=$1", branch) == ("Browser Test Branch",)
    page.fill("#branch-code", "A" + suffix)
    save()
    assert read("select name from branches where id=$1", branch) == ("Новое название " + suffix,)

    page.goto(url + "/admin/sections?tab=sections")
    page.locator("tr").filter(has_text="Q39-" + suffix).locator("a").click()
    cancel(page, page.locator("button[form=section-status]"))
    page.goto(url + "/admin/sections?create=true")
    page.select_option("#shelf-section-name", "Q39-" + suffix)
    page.fill("#shelf-name", "01")
    conflict("#shelf-name", 409, "shelf-conflict.png")
    expect(page.locator("#shelf-section-name")).to_have_value("Q39-" + suffix)
    page.fill("#shelf-name", "03")
    save()

    page.goto(url + "/admin/users?create=true")
    page.fill("#new-username", "browser-branch-" + suffix)
    page.fill("#new-full-name", "Сотрудник " + suffix)
    page.fill("#new-password", PASSWORD)
    page.select_option("#new-role", "branch")
    page.select_option("#new-branch", branch)
    conflict("#new-username", 422, "user-conflict.png")
    expect(page.locator("#new-role")).to_have_value("branch")
    expect(page.locator("#new-branch")).to_have_value(branch)
    expect(page.locator("#new-full-name")).to_have_value("Сотрудник " + suffix)
    expect(page.locator("#new-password")).to_have_value("")
    assert PASSWORD not in page.content()
    page.fill("#new-username", "second-" + suffix)
    page.fill("#new-password", PASSWORD)
    save()
    assert read("select branch_id::text,role from users where username=$1", "second-" + suffix) == (branch, "branch")

    page = open_as("archive")
    page.goto(url + "/placement?selected_box=" + placed)
    # No reservation: the old exceptional form must not be offered, but
    # a forged POST remains forbidden by the protected command.
    expect(page.locator('form[action="/placement/correct-box"]')).to_have_count(0)
    move = page.locator('form[action="/placement/move-box"]')
    choice = move.locator("select[name=shelf_id]").select_option(index=1)[0]
    previous = read("select shelf_id::text from box_placements where removed_at is null and box_id=$1", placed)
    rejection = page.request.post(url + "/placement/correct-box", form={
        "box_id": placed, "shelf_id": choice, "reason_code": "wrong_shelf",
    })
    assert rejection.ok and "Используйте обычное перемещение коробки" in rejection.text()
    assert read("select shelf_id::text from box_placements where removed_at is null and box_id=$1", placed) == previous
    page.goto(url + "/storage?box_id=" + placed)
    expect(page.get_by_role("button", name="Переместить", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Исправить фактическое размещение")).to_have_count(0)

    # Seed a real reservation through existing commands in the disposable DB.
    async def reserve():
        from uuid import UUID
        from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
        engine = create_async_engine(DATABASE_URL)
        try:
            async with AsyncSession(engine) as db:
                archive_id = await db.scalar(text("select id from users where username=:n"),
                                             {"n": f"browser-archive-{suffix}"})
                central_id = await db.scalar(text("select id from users where username=:n"),
                                             {"n": f"browser-central-{suffix}"})
                await PostgreSQLShipmentWorkflow(db).add_card_to_box(
                    actor_id=archive_id, box_id=UUID(placed), card_id=cards["archive", 2021])
                parent = await db.scalar(text("select id from archive_requests where requested_by=:u and status='draft'"),
                                         {"u": central_id})
                grouped = PostgreSQLGroupedRequests(db)
                await grouped.edit_draft(request_id=parent, actor_id=central_id, card_ids=[cards["archive", 2021]])
                await grouped.submit(request_id=parent, actor_id=central_id)
                await db.commit()
        finally:
            await engine.dispose()
    with ThreadPoolExecutor(1) as pool:
        pool.submit(asyncio.run, reserve()).result()
    page.reload()
    expect(page.get_by_role("button", name="Переместить", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Снять с полки")).to_have_count(0)
    page.get_by_role("link", name="Исправить фактическое размещение").click()
    expect(page.locator('form[action="/placement/move-box"]')).to_have_count(0)
    expect(page.locator('input[form="batch-move"]')).to_have_count(0)
    page.get_by_text("Исправить фактическое размещение", exact=True).click()
    form = page.locator('form[action="/placement/correct-box"]')
    shelf = form.locator("select[name=shelf_id]")
    choice = shelf.select_option(index=1)[0]
    form.locator("[name=reason_code]").select_option("wrong_shelf")
    page.screenshot(path=out / "placement.png")
    with page.expect_navigation():
        form.locator("button").click()
    expect(page.locator(".flash-success")).to_contain_text("Размещение исправлено")
    assert read("select shelf_id::text from box_placements where removed_at is null and box_id=$1", placed) == (choice,)
    assert read("select count(*) from archive_request_items where card_id=$1 and reservation_active", str(cards["archive", 2021])) == (1,)



def test_unconfirmed_navigation(examples, ui):
    """No response on the original page is not proof of rollback."""
    url, _, _, _, _, cards, rid, _ = examples
    open_as, out = ui
    page = open_as("archive")
    page.clock.install()
    action = "/writeoff/execute"
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)

    for outcome in ("204", "abort", "lost-after-commit"):
        page.goto(url + "/writeoff")
        form = page.locator(f'form[action="{action}"]').filter(has=page.locator(f'[value="{rid}"]'))
        key = form.locator("[name=command_id]").input_value()
        posts.clear()

        def respond(route):
            if outcome == "204":
                return route.fulfill(status=204)
            if outcome == "lost-after-commit":
                assert route.fetch(max_redirects=0).status == 303
            route.abort("aborted")

        page.route(url + action, respond, times=1)
        form.locator("button").click()
        event = "response" if outcome == "204" else "requestfailed"
        with page.expect_event(event, predicate=lambda item: item.url == url + action):
            page.get_by_role("dialog").get_by_role("button", name="Списать карту").click()
        expect(form).to_have_attribute("aria-busy", "true")
        page.clock.fast_forward(16000)
        expect(form.get_by_role("alert")).to_contain_text("Результат операции неизвестен")
        expect(form.locator("button")).to_be_disabled()
        assert form.get_attribute("aria-busy") is None
        form.evaluate("f => f.requestSubmit()")
        expect(page.get_by_role("dialog")).to_have_count(0)
        expect(form.locator("[name=command_id]")).to_have_value(key)
        assert posts == [url + action]
        committed = int(outcome == "lost-after-commit")
        assert read("select count(*) from command_ledger where command_id=$1", key) == (committed,)
        assert read("select count(*) from domain_events where aggregate_id=$1 and event_type='card.written_off'",
                    cards["central", 2021]) == (committed,)
        if committed:
            page.screenshot(path=out / "unknown.png")
        # Other forms are no longer blocked. Intercept logout without ending the fixture session.
        page.route(url + "/logout", lambda route: route.fulfill(status=204), times=1)
        with page.expect_request(url + "/logout"):
            page.locator('form[action="/logout"] button').click()
        form.get_by_role("link", name="Проверить состояние").click()
        assert posts == [url + action, url + "/logout"]
        expect(form).to_have_count(1 - committed)


def test_scan_diagnostics(caplog):
    from medarchive.routers.postgresql_packing import _scan_error
    from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService, QRFormatError

    with caplog.at_level("INFO", logger="medarchive.routers.postgresql_packing"):
        for payload in ("private-marker", '["private-marker"]'):
            with pytest.raises(QRFormatError) as error:
                PostgreSQLCardIntakeService.parse_payload(payload)
            message = _scan_error(error.value)
            assert "отсканируйте" in message and "JSON" not in message and "private-marker" not in message
            assert str(error.value) in caplog.text
    assert "private-marker" not in caplog.text
