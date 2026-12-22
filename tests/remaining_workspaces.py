"""P07-07B on an isolated database upgraded to head."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from urllib.parse import unquote
from uuid import UUID, uuid4

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import DomainEvent
from medarchive.presentation import civil_date, local_time, quantity
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.interaction_safety import examples
from tests.q39_workspaces import AUDIT, CAPTURES, SIZES, browser_context, screenshot, workspaces
from tests.test_postgresql_ui_browser_workspaces import DATABASE_URL, _login, postgres_browser_server


BOUNDARY = datetime(2025, 12, 31, 17, tzinfo=timezone.utc)


def test_krasnoyarsk_and_quantity():
    assert local_time(BOUNDARY - timedelta(microseconds=1)) == "31.12.2025 23:59"
    assert local_time(BOUNDARY) == "01.01.2026 00:00"
    assert civil_date(BOUNDARY.date()) == civil_date("2025-12-31") == "31.12.2025"
    counts = [0, 1, 2, 5, 11, 21, 22]
    assert [quantity(n, "карта") for n in counts] == [
        "0 карт", "1 карта", "2 карты", "5 карт", "11 карт", "21 карта", "22 карты"]
    assert [quantity(n, "коробка") for n in counts] == [
        "0 коробок", "1 коробка", "2 коробки", "5 коробок", "11 коробок", "21 коробка", "22 коробки"]


@pytest.fixture
async def populated(examples):
    url, suffix, initial, placed, boxes, cards, *_ = examples
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine) as db:
            ids = {role: await db.scalar(text("select id from users where username=:name"),
                                         {"name": f"browser-{role}-{suffix}"})
                   for role in ("admin", "archive", "central", "branch")}
            flow = PostgreSQLShipmentWorkflow(db)
            for role, box in [("archive", placed), ("central", boxes["central"])]:
                await flow.add_card_to_box(actor_id=ids[role], box_id=UUID(box), card_id=cards[role, 2022])
            branch = await db.scalar(text("select current_location_id from boxes where id=:id"),
                                     {"id": UUID(boxes["branch"])})
            archive = await db.scalar(text("select current_location_id from boxes where id=:id"),
                                      {"id": UUID(placed)})
            for number in range(6, 56):
                if number == 10:
                    await flow.create_box(location_id=archive, actor_id=ids["archive"])
                else:
                    await flow.create_box(location_id=branch, actor_id=ids["branch"])
            for sec in [-1, *range(51), 86400]:
                db.add(DomainEvent(event_type="admin.future_action", aggregate_type="future_kind",
                                   aggregate_id=uuid4(), actor_user_id=ids["admin"],
                                   occurred_at=BOUNDARY + timedelta(seconds=sec),
                                   payload={"raw": "DO_NOT_SHOW"}))
            await db.commit()
            return url, suffix, initial, placed, boxes
    finally:
        await engine.dispose()


def admin_checks(page, url, measure):
    page.goto(url + "/admin/audit?date_from=2026-01-01&date_to=2026-01-01")
    rows = page.locator("tbody tr")
    expect(rows).to_have_count(50)
    page.get_by_text("Далее", exact=True).click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("01.01.2026 00:00")
    expect(rows).to_contain_text("Другое событие")
    for code in ("admin.future_action", "future_kind", "DO_NOT_SHOW", "+00:00"):
        expect(page.locator("main")).not_to_contain_text(code)
    assert "date_from=2026-01-01" in page.url and "date_to=2026-01-01" in page.url
    measure("audit-page")
    page.get_by_text("Сбросить фильтры").click()
    expect(page).to_have_url(url + "/admin/audit")
    page.goto(url + "/admin/users")
    page.fill("#admin-user-query", "browser-branch-")
    page.select_option("#admin-user-status", "active")
    user = page.locator("[data-admin-user]:visible a")
    user.click()
    page.get_by_text("Полномочия", exact=True).click()
    for code in ("card_correct", "card_number_correct", "history_view"):
        expect(page.locator("main")).not_to_contain_text(code)
    measure("permissions")
    page.click("[data-list-back]")
    expect(user).to_be_focused()
    expect(page.locator("#admin-user-status")).to_have_value("active")
    expect(page.locator("#admin-user-query")).to_have_value("browser-branch-")
    page.fill("#admin-user-query", "browser-archive-")
    user.click()
    page.get_by_text("Полномочия", exact=True).click()
    page.locator("main summary").click()
    for code in ("card_number_correct", "dashboard_view", "card_writeoff_execute", "placement_correct"):
        expect(page.locator("main")).not_to_contain_text(code)
    measure("archive-permissions")
    for path, kind, query in [("sections?tab=shelves", "storage", "Q39-"),
                              ("couriers", "courier", "UAT-"), ("branches", "unit", "Browser")]:
        page.goto(url + "/admin/" + path)
        page.fill(f"#admin-{kind}-query", query)
        page.select_option(f"#admin-{kind}-status", "active")
        first = page.locator(f"[data-admin-{kind}]:visible a").first
        first.click()
        page.click("[data-list-back]")
        expect(first).to_be_focused()
        expect(page.locator(f"#admin-{kind}-query")).to_have_value(query)
        expect(page.locator(f"#admin-{kind}-status")).to_have_value("active")
    page.goto(url + "/analytics/storage?view=table&sort=number&placement=all")
    links = page.locator(".dashboard-table tbody a")
    assert links.all_inner_texts() == ["BX-1", "BX-10", "BX-4"]
    links.last.click()
    page.click("[data-list-back]")
    expect(links.last).to_be_focused()
    page.goto(url + "/search?registry=boxes")
    page.fill("#admin-object-query", "BX-")
    results = page.locator("#admin-object-results")
    results.get_by_text("Далее", exact=True).click()
    expect(results.locator("tbody tr")).to_have_count(5)
    box = results.locator("tbody a").last
    selected = box.get_attribute("href")
    box.click()
    measure("admin-box")
    page.click("[data-list-back]")
    expect(box).to_be_focused()
    expect(box).to_have_attribute("href", selected)
    expect(page.locator("#admin-object-query")).to_have_value("BX-")
    assert "BX-" not in page.url and "page=2" in page.url


def storage_checks(page, url, placed, query, measure):
    page.goto(url + "/placement")
    batch = page.locator("#batch-place")
    choices = page.locator('[form="batch-place"][name="box_ids"]')
    count = batch.locator("[data-box-count]")
    expect(count).to_have_text("Выбрано: 0")
    choices.first.check()
    choices.last.check()
    expect(count).to_have_text("Выбрано: 2")
    measure("archive-selection")
    choices.first.uncheck()
    expect(count).to_have_text("Выбрано: 1")
    batch.locator("[data-clear-boxes]").click()
    expect(count).to_have_text("Выбрано: 0")
    expect(batch.locator("button[type=submit]")).to_be_disabled()
    page.locator('.placement-tabs a[href$="move"]').click()
    entry = page.locator(f'a[href="/storage?box_id={placed}"]').first
    entry.click()
    page.click("[data-list-back]")
    expect(entry).to_be_focused()
    page.goto(url + "/storage/occupancy?view=map")
    box = page.locator(f'.report-box a[href*="{placed}"]')
    section = page.locator(".report-section").filter(has=box)
    section.locator(":scope > .archive-v14-item button").click()
    section.locator(".report-shelf").filter(has=box).locator("button").click()
    box.click()
    page.click("[data-list-back]")
    expect(box).to_be_focused()
    page.goto(url + "/storage?view=table&placement=placed&sort=count")
    link = page.locator(f'tbody a[href*="{placed}"]')
    link.click()
    expect(page.locator("main")).not_to_contain_text("сканир")
    measure("filled-box")
    page.click("[data-list-back]")
    expect(link).to_be_focused()
    assert "sort=count" in page.url and "placement=placed" in page.url
    page.goto(url + "/storage/occupancy?view=table")
    page.fill("#archive-report-search", query)
    expect(page.locator("#archive-report-results tbody tr")).to_have_count(1)
    measure("occupancy-result")
    link.click()
    page.click("[data-list-back]")
    expect(page.locator("#archive-report-search")).to_have_value(query)
    expect(link).to_be_focused()
    expect(page.locator("#archive-report-results tbody tr")).to_have_count(1)


def request_checks(page, url, role, query, measure):
    page.goto(url + "/requests/grouped?mode=all&period_from=2020-01-01")
    link = page.locator("tbody a").first
    link.click()
    page.click("#co-search-toggle")
    page.fill("#query", query)
    add = page.locator("#co-matches button")
    expect(add).to_have_count(2)
    measure(role + "-matches")
    for n in (1, 2):
        add.first.click()
        expect(page.locator("#draft-summary")).to_contain_text(f"Карт: {n}")
        expect(page.locator("#draft-composition tbody tr")).to_have_count(n)
        expect(page.locator("#query")).to_have_value(query)
        expect(page.locator("#co-search-pane")).to_be_visible()
        expect(add).to_have_count(2-n)
    for n in (1, 0):
        page.locator("#draft-composition button").first.click()
        expect(page.locator("#draft-summary")).to_contain_text(f"Карт: {n}")
        expect(add).to_have_count(2-n)
    # The server confirms rollback only on a tagged 409. Same form and C01 key survive.
    key = page.locator('#co-matches input[name="command_id"]').first
    before = key.input_value()
    page.route("**/requests/grouped/edit", lambda route: route.fulfill(
        status=409, headers={"X-Medarchive-Conflict": "retry"}), times=1)
    add.first.click()
    expect(page.locator("#draft-feedback")).to_contain_text("Повторите операцию")
    expect(page.locator("#query")).to_have_value(query)
    expect(page.locator("#query")).to_be_editable()
    expect(add.first).to_be_enabled()
    expect(key).to_have_value(before)
    page.route("**/requests/grouped/edit", lambda route: route.abort(), times=1)
    add.first.click()
    expect(page.locator("#draft-feedback")).to_contain_text("Результат операции неизвестен")
    expect(page.locator("#query")).to_have_value(query)
    expect(page.locator("#draft-actions button").first).to_be_disabled()
    measure(role + "-unknown")
    page.click("[data-list-back]")
    expect(link).to_be_focused()
    assert "mode=all" in page.url and "period_from=2020-01-01" in page.url


def test_context_acl_and_populated_q39(populated, tmp_path):
    url, suffix, initial, placed, boxes = populated
    out = Path(os.getenv("MEDARCHIVE_Q39_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    geometry = (AUDIT / "geometry.js.txt").read_text().replace(".filter(e=>", ".filter(e=>e.checkVisibility() && ")
    targets = Path(__file__).with_name("q39_geometry.js").read_text()
    events, rows, requests = [], [], []
    with sync_playwright() as pw, (out / "populated.jsonl").open("w") as log:
        for zoom in (100, 125, 150):
            zone = {100: "Pacific/Honolulu", 125: "Asia/Tokyo", 150: "Asia/Krasnoyarsk"}[zoom]
            with browser_context(pw, tmp_path / str(zoom), zoom, timezone_id=zone) as context:
                context.on("request", lambda req: requests.append(unquote(req.url)))
                context.on("weberror", lambda error: events.append(str(error.error)))
                context.on("dialog", lambda d: (events.append(d.type), d.dismiss()))
                page = context.new_page()
                page.set_default_timeout(15000)

                def measure(key):
                    page.mouse.move(0, 0)
                    if zoom in CAPTURES:
                        screenshot(page, out / f"{key}-{zoom}.png", zoom)
                    for width, height in SIZES:
                        page.set_viewport_size(dict(width=width, height=height))
                        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")
                        page.evaluate("scrollTo(0,0)")
                        metrics = page.evaluate(geometry)
                        assert abs(metrics["dpr"] - zoom / 100) < .01
                        assert abs(metrics["vw"] - width * 100 / zoom) <= 1
                        assert abs(metrics["vh"] - height * 100 / zoom) <= 1
                        page.locator(".skip-link").focus()
                        page.keyboard.press("Tab")
                        assert page.evaluate("document.activeElement.matches(':focus-visible')")
                        issues = page.evaluate(targets)
                        row = dict(screen=key, width=width, height=height, zoom=zoom, issues=issues, **metrics)
                        print(json.dumps(row, ensure_ascii=False), file=log, flush=True)
                        rows.append(row)
                    w, h = CAPTURES.get(zoom, (1366, 768))
                    page.set_viewport_size(dict(width=w, height=h))

                query = "Синтетика " + suffix
                for role in ("admin", "archive", "branch", "central"):
                    context.clear_cookies()
                    _login(page, url, f"browser-{role}-{suffix}")
                    if role == "admin":
                        admin_checks(page, url, measure)
                    elif role == "archive":
                        storage_checks(page, url, placed, query, measure)
                    else:
                        if role == "branch":
                            page.goto(url + "/packing")
                            opened = page.locator(f'a[href="/packing?box_id={initial}"]')
                            opened.click()
                            page.click("[data-branch-toggle=manual-panel]")
                            birth = page.locator("#manual-birth")
                            birth.fill("1980-01-02")
                            birth.blur()
                            expect(page.locator("#manual-birth + span")).to_have_text("02.01.1980")
                            expect(birth).to_have_value("1980-01-02")
                            measure("manual-intake")
                            page.click("[data-list-back]")
                            expect(opened).to_be_focused()
                            page.locator('.sidebar a[href="/search"]').click()
                            page.fill("#search-q", "Пациент")
                            correct = page.locator('#search-results a[href$="/correct"]').first
                            expect(correct).to_be_visible()
                            expect(page.locator("#search-results")).to_contain_text("23.05.1983")
                            measure("branch-search")
                            correct.click()
                            page.click("[data-list-back]")
                            expect(correct).to_be_focused()
                            expect(page.locator("#search-q")).to_have_value("Пациент")
                            assert page.request.get(url + "/admin/audit").status == 403
                            assert page.request.post(url + "/central/transfer/draft", form={
                                "box_id": boxes["central"], "courier_id": str(uuid4()),
                                "to_location_id": str(uuid4())}).status == 403
                        else:
                            page.goto(url + "/central/custody?mode=local")
                            page.click("#co-registry-search-toggle")
                            page.fill("#co-registry-query", query)
                            card = page.locator(".co-registry-card:visible a").first
                            card.click()
                            page.click("[data-list-back]")
                            expect(card).to_be_focused()
                            expect(page.locator("#co-registry-query")).to_have_value(query)
                            assert "mode=local" in page.url
                            for source in ("packing", "transfer"):
                                page.goto(url + "/central/" + source)
                                if source == "packing":
                                    opened = page.locator(f'a[href="/central/packing?box_id={boxes["central"]}"]')
                                    opened.click()
                                    page.click("[data-list-back]")
                                    expect(opened).to_be_focused()
                                page.check(f'#co-dispatch [value="{boxes["central"]}"]')
                                expect(page.locator("#co-dispatch output")).to_contain_text("1")
                                measure("central-" + source)
                        request_checks(page, url, role, query, measure)
    assert all("Синтетика" not in req and "Пациент" not in req and "browser-branch-" not in req for req in requests)
    assert len(rows) == 15 * 15
    assert not events, events
    failures = [r for r in rows if any(r[k] for k in ("overflow", "overlap", "clip", "issues"))]
    assert not failures, failures[:3]
