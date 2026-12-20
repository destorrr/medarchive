"""F51 on a dedicated, empty 0075 database. All changes to storage use protected commands."""
from datetime import date
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.routers.postgresql_archive import _box_summary
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.history_browser import capture_viewport
from tests.q39_workspaces import AUDIT, SIZES, browser_context, workspaces
from tests.test_postgresql_ui_browser_workspaces import DATABASE_URL, _login, postgres_browser_server


@pytest.fixture
def out(tmp_path):
    path = Path(os.getenv("MEDARCHIVE_PLACEMENT_ARTIFACTS", tmp_path))
    path.mkdir(exist_ok=True, parents=True)
    return path


def check_empty_box_action(page, tab):
    button = page.get_by_role("button", name="Создать пустую коробку", exact=True)
    if tab == "pack":
        expect(button).to_be_visible()
        expect(button).to_be_enabled()
    else:
        expect(button).to_have_count(0)
        expect(page.locator('header form[action^="/placement/new-internal-box"]')).to_have_count(0)


def test_empty(postgres_browser_server, out, tmp_path):
    url, suffix, _ = postgres_browser_server
    with sync_playwright() as pw:
        ctx = browser_context(pw, tmp_path / "empty", 100)
        page = ctx.pages[0]
        _login(page, url, "browser-archive-" + suffix)
        for tab in ("place", "pack", "move"):
            page.goto(url + "/placement?tab=" + tab)
            check_empty_box_action(page, tab)
            expect(page.locator(".placement-empty")).to_be_visible()
            if tab != "pack":
                expect(page.locator("main")).to_contain_text("Полки не настроены")
            capture_viewport(page, out / f"empty-{tab}.png")
        ctx.close()


@pytest.fixture
async def stock(workspaces):
    url, suffix, foreign, placed = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
            ids = {role: await db.scalar(text("SELECT id FROM users WHERE username=:u"),
                                        dict(u=f"browser-{role}-{suffix}"))
                   for role in ("archive", "central", "branch", "admin")}
            actor = ids["archive"]
            await PostgreSQLAdminService(db).set_permission(
                actor, code="history_view", enabled=True, actor_id=ids["admin"])
            loc = await db.scalar(text("SELECT id FROM locations WHERE kind='archive' AND is_active"))
            origin = await db.scalar(text("SELECT branch_id FROM users WHERE id=:u"), dict(u=ids["branch"]))
            shelves = list(await db.scalars(text(
                "SELECT id FROM archive_shelves WHERE section_name=:s ORDER BY shelf_name"), dict(s="Q39-" + suffix)))
            cards = [Card(service_year=2020+i % 4, card_number=f"С-{5000+i}",
                          full_name=f"Синтетический Пациент {i:03}" + (" Я"*50 if i == 6 else ""),
                          date_of_birth=date(1980, 1, 1), origin_branch_id=origin,
                          current_location_id=loc, status="active") for i in range(207)]
            db.add_all(cards)
            await db.flush()
            flow = PostgreSQLShipmentWorkflow(db)
            boxes = [await flow.create_box(location_id=loc, actor_id=actor, card_ids=[c.id for c in group])
                     for group in (cards[:3], cards[3:4], cards[4:5], [], [], [], [])]
            for box in boxes[1:3]:
                await PostgreSQLArchiveWorkflow(db).place_box(box_id=box.id, shelf_id=shelves[0], actor_id=actor)
            service = PostgreSQLGroupedRequests(db)
            rid = await service.create_draft(actor_id=ids["central"], card_ids=[c.id for c in cards[3:6]])
            await service.submit(request_id=rid, actor_id=ids["central"])
            await service.start_processing(request_id=rid, actor_id=actor)
            item = await db.scalar(text("SELECT id FROM archive_request_items WHERE request_id=:r AND card_id=:c"),
                                   dict(r=rid, c=cards[4].id))
            await service.mark_not_found(request_id=rid, item_id=item, actor_id=actor)
            # Compare the summary against the previous individual membership and reservation sets.
            scope = [b.id for b in boxes] + [UUID(placed)]
            summary = await _box_summary(db, scope)
            assert not (set(summary) - set(scope))
            for bid in scope:
                members = set(await db.scalars(text("""
                    SELECT c.id FROM cards c JOIN box_card_memberships m ON m.card_id=c.id
                    WHERE m.removed_at IS NULL AND m.box_id=:b
                """), dict(b=bid)))
                states = list(await db.scalars(text("""
                    SELECT status FROM archive_request_items
                    WHERE reservation_active AND card_id=ANY(CAST(:ids AS uuid[]))
                """), dict(ids=list(members))))
                row = summary.get(bid, {})
                assert row.get("amount", 0) == len(members)
                assert row.get("reserved", False) == bool(states)
                assert row.get("missing", False) == ("not_found" in states)
            return url, suffix, foreign, boxes, [str(s) for s in shelves], [str(c.id) for c in cards]
    finally:
        await engine.dispose()


def test_placement(stock, tmp_path, out):
    url, suffix, foreign, boxes, shelves, cards = stock
    metrics, errors = [], []
    geometry = (AUDIT / "geometry.js.txt").read_text()
    with sync_playwright() as pw:
        for zoom in (100, 125, 150):
            ctx = browser_context(pw, tmp_path / str(zoom), zoom)
            page = ctx.pages[0]
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, url, "browser-archive-" + suffix)
            assert page.request.get(url + "/placement?selected_box=" + foreign).status == 404
            assert page.goto(url + "/placement").ok
            for tab in ("place", "pack", "move"):
                if tab != "place":
                    page.click(f'.placement-tabs a[href$="{tab}"]')
                expect(page.locator(".placement-view")).to_have_attribute("data-tab", tab)
                check_empty_box_action(page, tab)
                expect(page.locator(".placement-tabs span")).to_have_text(["5", "202"])
                expect(page.locator("tr[data-item]")).to_have_count({"place": 5, "pack": 202, "move": 3}[tab])
                expect(page.locator("[data-box-count]")).to_have_text("Выбрано: 0")
                for w, h in SIZES:
                    page.set_viewport_size(dict(width=w, height=h))
                    page.evaluate("window.scrollTo(0,0)")
                    result = page.evaluate(geometry)
                    assert abs(result["dpr"] - zoom / 100) < .01
                    assert abs(result["vw"] * result["dpr"] - w) <= 1
                    assert abs(result["vh"] * result["dpr"] - h) <= 1
                    assert not any(result[k] for k in ("overflow", "overlap", "clip", "out")), result
                    name = f"{tab}-{w}-{zoom}.png"
                    capture_viewport(page, out / name)
                    metrics.append(dict(png=name, **result))
                page.locator("#placement-all").focus()
                page.keyboard.press("Space")
                n = {"place": 5, "pack": 201, "move": 1}[tab]
                expect(page.locator("[data-box-count]")).to_have_text(f"Выбрано: {n}")
                if tab == "pack":
                    assert cards[5] not in page.content()
                    expect(page.locator('tbody tr').filter(has_text="С-5005")).to_contain_text("Недоступна")
                    assert "С-5001" not in page.content()
                if tab == "move":
                    for box, label in zip(boxes[1:3], ("В резерве", "Есть ненайденные")):
                        row = page.locator("tr").filter(has_text=box.box_number)
                        expect(row).to_contain_text(label)
                        expect(row.locator('[name=box_ids], [data-assign], [action$="remove-box"]')).to_have_count(0)
                        row.locator("[popovertarget]").click()
                        expect(row.locator('a[href*="selected_box"]')).to_be_visible()
                        capture_viewport(page, out / f"reserved-{box.box_number}-{zoom}.png")
                        page.keyboard.press("Escape")
            if zoom == 150:
                page.set_viewport_size(dict(width=1366, height=768))
                exercise(page, url, boxes, cards, shelves, out)
                for role in ("branch", "central", "admin"):
                    ctx.clear_cookies()
                    _login(page, url, f"browser-{role}-{suffix}")
                    for tab in ("place", "pack", "move"):
                        assert page.request.get(url + "/placement?tab=" + tab).status == 403
            assert not errors
            ctx.close()
    assert len(metrics) == 45
    (out / "matrix.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2))


def exercise(page, url, boxes, cards, shelves, out):
    def shot(name):
        target = {"add-card": "form[action$='add-card']", "contents": "#repack-dialog",
                  "repack": "#repack-dialog", "correct": ".correction", "missing": "#repack-dialog",
                  "no-match": "#placement-empty", "pack-selection": ".placement-batch"}.get(name)
        if target:
            page.locator(target).evaluate("el => el.scrollIntoView({block:'center', behavior:'instant'})")
        capture_viewport(page, out / (name + ".png"))

    def tab(mode):
        page.click(f'.placement-tabs a[href$="{mode}"]')
        expect(page.locator(".placement-view")).to_have_attribute("data-tab", mode)

    def row(i):
        return page.locator("tr").filter(has=page.locator(f'a[href="/storage?box_id={boxes[i].id}"]'))

    def menu(i):
        trigger = row(i).locator("[popovertarget]")
        trigger.focus()
        page.keyboard.press("Enter")
        popup = row(i).locator(":popover-open")
        expect(popup).to_be_visible()
        return popup

    def assign(i, target, key):
        popup = menu(i)
        shot(key + "-menu")
        popup.locator("[data-assign]").click()
        dialog = page.locator("#placement-single")
        dialog.locator("select").select_option(target)
        shot(key + "-dialog")
        dialog.locator(".btn-primary").click()
        expect(page.locator(".flash-success")).to_be_visible()

    def batch(target):
        page.locator(".placement-batch select").select_option(target)
        page.locator('.placement-batch [type="submit"]').click()

    def confirm(i, action):
        menu(i).locator(f'form[action$="/{action}"] button').click()
        dialog = page.locator("dialog.ma-confirm")
        expect(dialog).to_be_visible()
        shot(action)
        dialog.locator(".btn-primary").click()
        expect(page.locator(".flash-success")).to_be_visible()

    page.set_default_timeout(10000)
    query = page.locator("#placement-query")
    source = page.locator("#placement-source")
    source.select_option(shelves[1])
    expect(page.locator("#placement-empty")).to_be_visible()
    shot("no-match")
    source.select_option(shelves[0])
    query.fill(boxes[2].box_number.lower())
    expect(page.locator("tbody tr:visible")).to_have_count(1)
    row(2).locator("[data-search]").click()
    expect(page.locator('[action$="add-card"], [action$="remove-card-from-box"], #place-dialog')).to_have_count(0)
    expect(page.locator("main")).to_contain_text("ненайденные")
    shot("missing")
    page.click("[data-list-back]")
    expect(query).to_have_value(boxes[2].box_number.lower())
    expect(source).to_have_value(shelves[0])
    expect(row(2).locator("[data-search]")).to_be_focused()
    query.fill("")
    menu(1).locator('a[href*="selected_box"]').click()
    page.click(".correction summary")
    correction = page.locator(".correction form")
    correction.locator("[name=shelf_id]").select_option(shelves[1])
    assert not correction.evaluate("f => f.checkValidity()")
    correction.locator("[name=reason_code]").select_option("wrong_shelf")
    shot("correct")
    correction.locator("button").click()
    expect(row(1)).to_contain_text("В резерве")
    assert row(1).get_attribute("data-shelf") == shelves[1]
    tab("pack")
    query.fill("пациент 006")
    expect(page.locator("tbody tr:visible")).to_have_count(1)
    page.check("#placement-all")
    query.fill("")
    assert page.locator("#placement-all").evaluate("el => el.indeterminate")
    page.check(f'input[value="{cards[7]}"]')
    expect(page.locator("[data-box-count]")).to_have_text("Выбрано: 2")
    shot("pack-selection")
    page.click("#internal-box-form .btn-primary")
    expect(page.locator(".placement-tabs span")).to_have_text(["6", "200"])
    expect(page.locator("[data-box-count]")).to_have_text("Выбрано: 0")
    page.get_by_role("button", name="Создать пустую коробку").click()
    expect(page.locator(".placement-tabs span")).to_have_text(["7", "200"])
    expect(page.locator(".placement-view")).to_have_attribute("data-tab", "pack")
    shot("created")
    tab("place")
    popup = menu(0)
    for path in (f"/history/box/{boxes[0].id}", f"/boxes/{boxes[0].id}/label", f"/boxes/{boxes[0].id}/register"):
        expect(popup.locator(f'a[href="{path}"]')).to_be_visible()
        assert page.request.get(url + path).ok
    page.keyboard.press("Escape")
    row(0).locator("[data-search]").click()
    expect(page.locator('[action$="remove-card-from-box"]')).to_have_count(3)
    shot("contents")
    page.locator('button[form^="extract-"]').first.click()
    expect(page.locator('[action$="remove-card-from-box"]')).to_have_count(2)
    add = page.locator('form[action$="add-card"]')
    add.locator("select").select_option(cards[0])
    shot("add-card")
    add.locator("button").click()
    expect(page.locator('[action$="remove-card-from-box"]')).to_have_count(3)
    repack = page.locator('form[action$="repack"]')
    repack.locator("input[type=checkbox]").first.check()
    repack.locator("select").select_option(str(boxes[3].id))
    shot("repack")
    repack.locator('[type="submit"]').click()
    expect(page.locator('[action$="remove-card-from-box"]')).to_have_count(2)
    page.click("[data-list-back]")
    expect(row(0).locator("[data-search]")).to_be_focused()
    assign(0, shelves[0], "place")
    expect(row(0)).to_have_count(0)
    for i in (3, 4):
        row(i).locator("[type=checkbox]").check()
    batch(shelves[0])
    expect(page.locator(".flash-success")).to_be_visible()
    tab("move")
    for i in (3, 4):
        assert row(i).get_attribute("data-shelf") == shelves[0]
        row(i).locator("[type=checkbox]").check()
    batch(shelves[1])
    expect(page.locator(".flash-success")).to_be_visible()
    for i in (3, 4):
        assert row(i).get_attribute("data-shelf") == shelves[1]
    assign(0, shelves[1], "move")
    row(0).locator("[data-search]").click()
    expect(page.locator('[action$="remove-card-from-box"]')).to_have_count(0)
    denied = page.request.post(url + "/placement/remove-card-from-box",
                               form=dict(box_id=str(boxes[0].id), card_id=cards[1], command_id=str(uuid4())))
    assert denied.status == 200 and "flash-error" in denied.text()
    page.reload()
    expect(page.locator(".compact-cards tbody tr")).to_have_count(2)
    page.click("[data-list-back]")
    confirm(4, "remove-box")
    tab("place")
    confirm(4, "write-off-box")
    expect(row(4)).to_have_count(0)
    # A different request commits first. The stale batch must have no partial effect.
    for i in (5, 6):
        row(i).locator("[type=checkbox]").check()
    command = dict(box_id=str(boxes[5].id), shelf_id=shelves[0], command_id=str(uuid4()))
    for _ in range(2):
        assert page.request.post(url + "/placement/box", form=command, max_redirects=0).status == 303
    batch(shelves[1])
    expect(page.locator(".flash-error")).to_be_visible()
    expect(row(5)).to_have_count(0)
    expect(row(6).locator("[type=checkbox]")).to_be_checked()
    expect(page.locator(".placement-batch select")).to_have_value(shelves[1])
    shot("stale")
    batch(shelves[1])
    expect(page.locator(".flash-success")).to_be_visible()
    expect(row(6)).to_have_count(0)
    shot("retry")
