"""P07-08. Live transient states missing from the three Q39 page inventories."""
import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.history_browser import capture_viewport, history_data
from tests.interaction_safety import examples
from tests.q39_workspaces import AUDIT, CAPTURES, COURIER, SIZES, browser_context, workspaces
from tests.test_postgresql_ui_browser_workspaces import PASSWORD, _login, postgres_browser_server


# Only the top layer participates in hit testing while a modal is open.
GEOMETRY = (AUDIT / "geometry.js.txt").read_text().replace(
    ".filter(e=>", ".filter(e=>e.checkVisibility() && (!modal || modal.contains(e)) && "
).replace("const doc=", "const modal=document.querySelector('dialog:modal'),doc=")
PASSWORD_LAYOUT = Path(__file__).with_name("password_geometry.js").read_text()
TARGETS = Path(__file__).with_name("final_targets.js").read_text()


def measure(page, out, log, zoom, key, failures):
    initial = page.viewport_size
    page.mouse.move(0, 0)
    for width, height in SIZES:
        page.set_viewport_size(dict(width=width, height=height))
        page.evaluate("""async () => {
            await document.fonts.ready;
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
        }""")
        # Match Q39: measure from the document origin, with the fixed skip link
        # outside the viewport. An already scrolled page moves the menu behind it.
        page.evaluate("window.scrollTo(0, 0)")
        metrics = page.evaluate(GEOMETRY)
        assert abs(metrics["dpr"] - zoom / 100) < .01
        assert abs(metrics["vw"] - width * 100 / zoom) <= 1
        assert abs(metrics["vh"] - height * 100 / zoom) <= 1
        issues = page.evaluate(TARGETS)
        if key == "archive-courier-200":
            layout = page.locator(".request-controls").evaluate("""row => {
                const controls = [...row.querySelectorAll('#prepare-issue select, #prepare-issue button, :scope > button')];
                const bounds = controls.map(el => el.getBoundingClientRect());
                const centers = bounds.map(r => r.y + r.height / 2);
                return {width:row.clientWidth, centers, widths:bounds.map(r => r.width)};
            }""")
            metrics["courier_layout"] = layout
            assert len(layout["centers"]) == 3
            if layout["width"] >= 820 and max(layout["centers"]) - min(layout["centers"]) > 1:
                issues.append(["courier controls wrapped", layout])
        if key.startswith("branch-password-"):
            layout = page.evaluate(PASSWORD_LAYOUT)
            issues.extend(layout.pop("issues"))
            metrics["password_layout"] = layout
        row = dict(screen=key, width=width, height=height, zoom=zoom, issues=issues, **metrics)
        failed = any(row[k] for k in ("overflow", "overlap", "clip", "issues"))
        if failed or (width, height) == CAPTURES.get(zoom):
            row["png"] = f"{key}-{width}x{height}-{zoom}.png"
            page.evaluate("""() => {
                if (document.querySelector("dialog:modal")) return;
                const target = document.querySelector('[id^=qr-matches-] form, #conflict-panel, #change-courier, [role=alert]:not(:empty), #co-external-form:not([hidden]), #search-results:not(:empty)') ||
                    (document.activeElement !== document.body && document.activeElement);
                if (target) target.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
                window.scrollTo(0, window.scrollY);
            }""")
            capture_viewport(page, out / row["png"])
            modal = page.locator("dialog[open]")
            if modal.count() and modal.evaluate("el => el.scrollHeight > el.clientHeight + 1"):
                row["actions_png"] = row["png"].replace(".png", "-actions.png")
                modal.evaluate("el => el.scrollTop = el.scrollHeight")
                capture_viewport(page, out / row["actions_png"])
        print(json.dumps(row, ensure_ascii=False), file=log, flush=True)
        if failed:
            failures.append(row)
    page.set_viewport_size(initial)


def password_feedback(page, field, message):
    target = page.locator(f'[name="{field}"]')
    expect(page.get_by_role("alert")).to_have_count(1)
    expect(page.locator("#field-error")).to_have_text(message)
    expect(target).to_have_attribute("aria-invalid", "true")
    expect(target).to_have_attribute("aria-describedby", "field-error")
    expect(target).to_be_focused()
    for control in page.locator('input[type="password"]').all():
        expect(control).to_have_value("")
        assert not control.get_attribute("value")


def password_states(page, url, suffix, branch_id, shot):
    """S02. Change normally, then repeat after an actual administrator reset."""
    login = "browser-branch-" + suffix
    current = page.locator('[name=current_password]')
    new = page.locator('[name=new_password]')
    save = page.get_by_role("button", name="Сохранить пароль")
    _login(page, url, login)
    assert page.goto(url + "/password/change").headers["cache-control"] == "no-store"

    for mode in ("ordinary", "required"):
        if mode == "required":
            page.context.clear_cookies()
            _login(page, url, "browser-admin-" + suffix)
            page.goto(f"{url}/admin/users/{branch_id}?tab=security")
            page.get_by_role("button", name="Сбросить пароль", exact=True).click()
            page.fill("#admin-reset-dialog [name=admin_password]", PASSWORD)
            page.get_by_role("button", name="Сгенерировать временный пароль").click()
            # No screenshot or measurement of the temporary credential page.
            temporary = page.locator("main code").inner_text()
            page.context.clear_cookies()
            page.goto(url + "/login")
            page.fill("#username", login)
            page.fill("#password", temporary)
            page.press("#password", "Enter")
            page.wait_for_url("**/password/change")
            expect(current).to_have_count(0)
            expect(page.locator(".login-card p")).to_contain_text("сброшен администратором")
            assert page.request.get(url + "/dashboard").status == 403
            previous = temporary
        else:
            previous = PASSWORD
            expect(current).to_be_visible()
            current.focus()
            page.keyboard.press("Tab")
            expect(new).to_be_focused()

        expect(new).to_have_value("")
        expect(page.get_by_role("alert")).to_have_count(0)
        shot(mode)
        new.press_sequentially("abc")
        assert new.evaluate("e => e.validity.tooShort")
        for reason, value, message in (
            ("length", "Я" * 37, "Пароль должен содержать от 4 символов до 72 байт"),
            ("reuse", previous, "Укажите новый пароль"),
        ):
            if mode == "ordinary":
                current.fill(previous)
            new.fill(value)
            expect(page.get_by_role("alert")).to_have_count(0)
            with page.expect_navigation() as response:
                new.press("Enter")
            assert response.value.status == 422 and response.value.headers["cache-control"] == "no-store"
            password_feedback(page, "new_password", message)
            expect(current).to_have_count(int(mode == "ordinary"))
            shot(mode + "-" + reason)
            page.keyboard.press("Tab")
            expect(save).to_be_focused()
            page.keyboard.press("Tab")
            expect(page.get_by_role("button", name="Выйти")).to_be_focused()
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Shift+Tab")
            expect(new).to_be_focused()

        if mode == "ordinary":
            current.fill(previous)
        else:
            assert page.request.get(url + "/dashboard").status == 403
        new.fill(PASSWORD + "-" + mode)
        with page.expect_navigation():
            new.press("Enter")
        assert "/password/change" not in page.url
        assert page.request.get(url + "/dashboard").status == 200


def branch_states(page, url, suffix, boxes, cards, initial, shot):
    page.goto(url + "/login")
    shot("login")
    page.fill("#username", "browser-branch-" + suffix)
    page.fill("#password", "wrong")
    page.press("#password", "Enter")
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.locator("#password")).to_have_value("")
    shot("login-error")
    _login(page, url, "browser-branch-" + suffix)
    page.goto(url + "/password/change")
    page.fill("[name=current_password]", "wrong")
    page.fill("[name=new_password]", "not-retained")
    with page.expect_navigation() as response:
        page.click('form[action="/password/change"] button')
    assert response.value.status == 403 and response.value.headers["cache-control"] == "no-store"
    password_feedback(page, "current_password", "Неверный действующий пароль")
    expect(page.locator("[name=current_password]")).to_be_focused()
    assert all(not f.input_value() for f in page.locator("[type=password]").all())
    shot("password-error")
    page.keyboard.press("Tab")
    expect(page.locator("[name=new_password]")).to_be_focused()
    assert page.goto(url + "/admin/users").status == 403
    shot("denied")
    page.goto(url + "/packing")
    year = page.locator('.branch-create input[name="service_year"]')
    year.fill("2")
    page.click(".branch-create button")
    assert year.evaluate("e => !e.validity.valid")
    shot("year-error")
    page.locator('form[action="/packing/write-off-box"] button:enabled').first.click()
    dialog(page, shot, "box-writeoff")
    page.goto(url + "/search")
    field = page.locator("#search-q")
    results = page.locator("#search-results")
    expect(page.locator("#state-empty")).to_be_visible()
    shot("search-empty")
    held = []
    page.route("**/search/results*", lambda route: held.append(route), times=1)
    with page.expect_request("**/search/results*"):
        field.fill("Пациент")
    expect(results).to_contain_text("Идёт поиск")
    shot("search-pending")
    held[0].fulfill(status=500)
    expect(results.get_by_role("alert")).to_be_visible()
    shot("search-error")
    field.fill("Несуществующий")
    expect(page.locator("#state-noresults")).to_be_visible()
    shot("search-none")
    page.goto(url + f"/cards/{cards['branch', 2021]}/correct")
    page.fill("[name=reason]", "   ")
    page.click('form[action$="/correct"] button')
    expect(page.locator("[name=reason]")).to_be_focused()
    shot("correction-error")
    page.goto(url + initial)
    page.get_by_text("Изменить год", exact=True).click()
    shot("year-edit")
    page.fill("#qr_payload", "[]")
    page.press("#qr_payload", "Enter")
    expect(page.get_by_role("alert")).to_be_visible()
    shot("intake-error")
    page.click("[data-branch-toggle=manual-panel]")
    page.fill("#manual-number", "Q40-" + suffix)
    page.fill("#manual-name", "Синтетика " + suffix)
    page.fill("#manual-birth", "1980-01-01")
    page.click("#manual-panel button[type=submit]")
    expect(page.locator("#conflict-panel")).to_be_visible()
    shot("manual-conflict")
    scan(page, url, suffix, "branch", boxes, shot)


def scan(page, url, suffix, role, boxes, shot):
    box = boxes[role]
    page.goto(url + ("/central" if role == "central" else "") + "/packing?box_id=" + box)
    field = page.locator("#scan-" + box)
    matches = page.locator("#qr-matches-" + box)
    field.fill("bad")
    field.press("Enter")
    expect(matches.get_by_role("alert")).to_be_visible()
    expect(field).to_be_focused()
    shot("scan-error")
    page.keyboard.insert_text(json.dumps(dict(version=1, card_number=role + suffix,
        full_name="Синтетика " + suffix, birth_date="1980-01-01", phone="000"), ensure_ascii=False))
    page.keyboard.press("Enter")
    expect(matches.locator("form")).to_have_count(2)
    shot("scan-choice")
    if role == "central":
        with page.expect_navigation():
            matches.locator("form").filter(has_text="2020").locator("button").click()
        expect(field).to_be_focused()


def dialog(page, shot, key, confirm=None):
    modal = page.locator("dialog[open]")
    expect(modal).to_be_visible()
    shot(key)
    if confirm:
        with page.expect_navigation():
            modal.get_by_role("button", name=confirm, exact=True).click()
    else:
        page.keyboard.press("Escape")
    expect(modal).to_have_count(0)


def central_states(page, url, suffix, boxes, cards, shot):
    scan(page, url, suffix, "central", boxes, shot)
    for origin in ("packing", "transfer"):
        page.goto(url + "/central/" + origin)
        form = page.locator('form[action="/central/transfer/draft"]')
        form.locator("select[name=courier_id]").select_option(index=1)
        with page.expect_navigation():
            form.evaluate("f => HTMLFormElement.prototype.submit.call(f)")
        expect(form.get_by_role("alert")).to_have_count(1)
        shot(origin + "-error")
    page.goto(url + f"/central/custody?selected_card={cards['central', 2022]}")
    page.click("#co-external-open")
    page.select_option("#co-external-target", "at_court")
    page.fill("#co-external-form textarea", "Синтетическая проверка")
    shot("custody-form")
    page.click("#co-external-form .btn-primary")
    dialog(page, shot, "custody-confirm", "Подтвердить")
    page.click(f'[data-return-card="{cards["central", 2022]}"]')
    page.fill("#co-return-dialog textarea", "Контрольный возврат")
    dialog(page, shot, "custody-return", "Подтвердить возврат")
    expect(page.locator('[data-return-card]')).to_have_count(0)
    page.goto(url + "/writeoff?query=Несуществующий")
    expect(page.locator('form[action="/writeoff/submit"]')).to_have_count(0)
    shot("writeoff-empty")


def archive_states(page, url, paths, placed, empty, rid, shot):
    page.goto(url + "/storage?box_id=" + placed)
    page.get_by_role("button", name="Переместить", exact=True).click()
    dialog(page, shot, "move")
    page.click('form[action="/placement/remove-box"] button')
    dialog(page, shot, "remove-shelf")
    page.goto(url + "/placement?selected_box=" + empty)
    page.click('form[action="/placement/write-off-box"] button')
    dialog(page, shot, "box-writeoff")
    page.goto(url + paths["incoming"])
    page.locator("article summary").first.click()
    shot("manifest")
    page.get_by_role("button", name="Добавить лишнюю коробку").click()
    dialog(page, shot, "extra-box")
    page.locator('form[action="/receive/discrepancy"] button[aria-label]').first.click()
    dialog(page, shot, "missing-box")
    page.fill("[name=actual_count]", "0")
    page.click('form[action="/receive/box"] button')
    dialog(page, shot, "receipt-confirm", "Подтвердить")
    expect(page.locator('form[action="/receive/box"]')).to_have_count(1)
    expect(page.locator("article").first).to_contain_text("Курьер")
    shot("receipt-mismatch")
    page.goto(url + paths["processing"])
    page.get_by_role("button", name="Начать обработку", exact=True).click()
    dialog(page, shot, "request-start", "Подтвердить")
    result = page.locator('select[aria-label^="Изменить результат"]')
    for label, key in [("Исключена архивом", "exclude"), ("Не найдена", "not-found")]:
        result.select_option(label=label)
        dialog(page, shot, key)
    page.get_by_role("button", name="Отменить заявку").click()
    dialog(page, shot, "cancel")
    expect(page.locator(".issue-table tbody tr")).to_have_count(1)
    expect(page.locator("#prepare-issue")).to_have_count(0)
    page.locator("input[form=found]").check()
    page.click("#found button[type=submit]")
    dialog(page, shot, "found", "Подтвердить")
    form = page.locator("#prepare-issue")
    expect(form.locator('select[name^="issue_"]')).to_have_count(0)
    form.locator('[name=courier_id]').select_option(label=COURIER)
    shot("issue")
    form.get_by_role("button", name="Подготовить единое отправление").click()
    page.get_by_role("link", name="Печать реестра", exact=True).wait_for()
    expect(page.locator("#change-courier option:checked")).to_have_text(COURIER)
    page.locator("#change-courier select").focus()
    page.keyboard.press("Tab")
    expect(page.locator("#change-courier button")).to_be_focused()
    shot("courier")
    page.get_by_role("button", name="Передать все карты курьеру").click()
    dialog(page, shot, "handover", "Подтвердить")
    expect(page.locator("#change-courier")).to_have_count(0)
    expect(page.locator(".flash-success")).to_be_visible()
    shot("in-transit")
    page.goto(url + "/writeoff")
    page.locator('form[action="/writeoff/execute"]').filter(has=page.locator(f'[value="{rid}"]')).locator("button").click()
    dialog(page, shot, "writeoff", "Списать карту")
    expect(page.locator(".flash-success")).to_be_visible()


def admin_states(page, url, suffix, ids, shot):
    page.goto(url + "/admin/card-restore")
    shot("restore-empty")
    page.fill("[name=query]", suffix)
    page.press("[name=query]", "Enter")
    form = page.locator('form[action="/admin/card-restore"][method=post]')
    form.locator("[name=reason]").fill("   ")
    with page.expect_navigation():
        form.evaluate("f => HTMLFormElement.prototype.submit.call(f)")
    expect(form.get_by_role("alert")).to_have_count(1)
    shot("restore-error")
    form.locator("[name=reason]").fill("Сверка с оригиналом")
    form.locator("button").click()
    dialog(page, shot, "restore")
    page.goto(url + "/admin/incidents")
    shot("incidents")
    for tab, selector in (("profile", "status"), ("security", "reset")):
        page.goto(url + f"/admin/users/{ids['branch']}?tab={tab}")
        page.click(f'button[onclick*="admin-{selector}-dialog"]')
        dialog(page, shot, selector)
    page.goto(url + "/admin/sections?create=true")
    page.select_option("#shelf-section-name", "Q39-" + suffix)
    page.fill("#shelf-name", "01")
    page.click("form.admin-v6-form button.btn-primary")
    expect(page.locator("#shelf-name")).to_be_focused()
    shot("shelf-error")
    page.goto(url + "/admin/branches?create=true")
    page.fill("#branch-name", "Проверка " + suffix)
    page.fill("#branch-code", "B" + suffix)
    page.click("form.admin-v6-form button.btn-primary")
    page.goto(url + "/admin/branches?create=true")
    page.fill("#branch-name", "Повтор " + suffix)
    page.fill("#branch-code", "B" + suffix)
    page.click("form.admin-v6-form button.btn-primary")
    expect(page.locator("#branch-code")).to_be_focused()
    shot("branch-error")
    page.goto(url + "/admin/users?create=true")
    page.fill("#new-username", "browser-branch-" + suffix)
    page.fill("#new-full-name", "Сотрудник " + suffix)
    page.fill("#new-password", PASSWORD)
    page.select_option("#new-role", "archive")
    page.click("form.admin-v6-form button.btn-primary")
    expect(page.locator("#new-username")).to_be_focused()
    expect(page.locator("#new-password")).to_have_value("")
    shot("user-error")
    page.goto(url + "/admin/audit?date_from=2100-01-01")
    expect(page.locator("main")).to_contain_text("События не найдены по заданным фильтрам")
    shot("audit-empty")
    page.goto(url + "/admin/couriers?create=true")
    expect(page.locator("form.admin-v6-form")).to_be_visible()
    shot("new-courier")
    page.goto(url + f"/admin/users/{ids['archive']}?tab=history")
    expect(page.locator(".admin-v6-tabs")).to_be_visible()
    shot("user-history")


def receive_issue(page, url, shot):
    page.goto(url + "/branch/receive")
    expect(page.locator(".receipt-shipment .badge-in_transit").first).to_be_visible()
    shot("register")
    page.get_by_role("link", name="Открыть отправление", exact=True).first.click()
    page.fill("[name=actual_count]", "1")
    page.locator("[name=composition_mismatch]").select_option("false")
    shot("incoming")
    page.click('form[action="/receive/issue"] button')
    dialog(page, shot, "receipt", "Подтвердить")
    expect(page.locator("article").first).to_contain_text("Приёмка подтверждена")
    shot("completed")


@pytest.mark.parametrize("zoom", [100, 125, 150])
def test_final_states(examples, history_data, tmp_path, zoom):
    url, suffix, _, placed, boxes, cards, rid, _ = examples
    _, _, ids, paths = history_data
    out = Path(os.getenv("MEDARCHIVE_FINAL_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    failures, events = [], []
    with sync_playwright() as pw, browser_context(pw, tmp_path / "profile", zoom) as context, (
        out / f"states-{zoom}.jsonl"
    ).open("w") as log:
        context.on("dialog", lambda d: (events.append(d.type), d.dismiss()))
        context.on("weberror", lambda e: events.append(str(e.error)))
        page = context.pages[0]
        page.set_default_timeout(10000)
        for role in ("branch", "central", "archive", "admin", "branch-receive"):
            context.clear_cookies()

            def shot(key):
                measure(page, out, log, zoom, f"{role}-{key}", failures)

            if role == "branch-receive":
                _login(page, url, "browser-branch-" + suffix)
                receive_issue(page, url, shot)
                continue
            if role == "branch":
                branch_states(page, url, suffix, boxes, cards, paths["branch"]["packing"], shot)
                continue
            _login(page, url, f"browser-{role}-{suffix}")
            if role == "central":
                central_states(page, url, suffix, boxes, cards, shot)
            elif role == "archive":
                archive_states(page, url, paths["archive"], placed, boxes["archive"], rid, shot)
            else:
                admin_states(page, url, suffix, ids, shot)
        context.clear_cookies()
        password_states(page, url, suffix, ids["branch"],
                        lambda key: measure(page, out, log, zoom, "branch-password-" + key, failures))
    assert not events, events
    assert not failures, failures[:3]
