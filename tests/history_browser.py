"""P07-07A. Reproducible Chromium evidence on an isolated database."""

from base64 import b64decode
from datetime import date
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_writeoff import PostgreSQLCardWriteoffRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.q39_workspaces import AUDIT, CAPTURES, SIZES, workspaces, browser_context
from tests.test_postgresql_ui_browser_workspaces import (
    DATABASE_URL,
    _login,
    postgres_browser_server,
    postgres_chromium,
)


@pytest.fixture
async def history_data(workspaces):
    url, suffix, box, placed = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            ids = {
                r: await db.scalar(
                    text("SELECT id FROM users WHERE username=:u"), dict(u=f"browser-{r}-{suffix}")
                )
                for r in ("admin", "archive", "central", "branch")
            }
            admin = PostgreSQLAdminService(db)
            for role in ("central", "archive"):
                await admin.set_permission(
                    ids[role], code="history_view", enabled=True, actor_id=ids["admin"]
                )
            branch, origin = (
                await db.execute(
                    text("SELECT origin_branch_id,origin_location_id FROM boxes WHERE id=:id"), dict(id=box)
                )
            ).one()
            destination = await db.scalar(text("SELECT id FROM locations WHERE kind='archive'"))
            central = await db.scalar(text("SELECT id FROM locations WHERE kind='central_office'"))
            courier = await db.scalar(text("SELECT id FROM couriers WHERE is_active LIMIT 1"))
            request = await db.scalar(
                text("SELECT id FROM archive_requests WHERE requested_by=:actor"), dict(actor=ids["central"])
            )
            empty = Card(
                service_year=2024,
                card_number=suffix + "-C",
                full_name="Пациент Контрольный",
                date_of_birth=date(1980, 1, 1),
                origin_branch_id=branch,
                current_location_id=central,
                status="active",
                custody_status="available",
            )
            db.add(empty)
            await db.flush()
            writeoff = await PostgreSQLCardWriteoffRequests(db).submit(
                actor_id=ids["central"], card_id=empty.id, reason_code="lost"
            )
            await db.execute(
                text("""INSERT INTO domain_events(aggregate_type,aggregate_id,event_type,actor_user_id,payload)
                SELECT 'box',CAST(:box AS uuid),'box.service_year_changed',:actor,
                    jsonb_build_object('reason','Контрольная запись '||n,'private','SECRET-P07')
                FROM generate_series(1,51) n"""),
                dict(box=box, actor=ids["branch"]),
            )

            flow = PostgreSQLShipmentWorkflow(db)
            local = await flow.create_box(actor_id=ids["branch"], location_id=origin, service_year=2024)
            central_box = await flow.create_box(actor_id=ids["central"], location_id=central)
            (shipment,) = await flow.create_box_drafts(
                actor_id=ids["branch"],
                from_location_id=origin,
                to_location_id=destination,
                assignments=[(UUID(box), courier)],
                command_id=uuid4(),
            )
            await flow.hand_over(shipment_id=shipment.id, actor_id=ids["branch"])
            await db.commit()
            await flow.receive_box(
                shipment_id=shipment.id, box_id=UUID(box), actor_id=ids["archive"], actual_count=1
            )
            await db.commit()
            card = await db.scalar(
                text("SELECT card_id FROM box_card_memberships WHERE box_id=:id"), dict(id=box)
            )
            requests = PostgreSQLGroupedRequests(db)
            submitted = await requests.create_draft(actor_id=ids["branch"], card_ids=[card])
            await requests.submit(actor_id=ids["branch"], request_id=submitted)
            pending = await flow.create_box(actor_id=ids["branch"], location_id=origin, service_year=2024)
            await PostgreSQLCardIntakeService(db).register_manual(
                actor_id=ids["branch"],
                box_id=pending.id,
                card_number=suffix + "-T",
                full_name="Пациент Пример",
                birth_date="1984-05-01",
                phone="",
                confirmed=True,
            )
            (incoming,) = await flow.create_box_drafts(
                actor_id=ids["branch"],
                from_location_id=origin,
                to_location_id=destination,
                assignments=[(pending.id, courier)],
                command_id=uuid4(),
            )
            await flow.hand_over(shipment_id=incoming.id, actor_id=ids["branch"])
            await db.commit()
            return (
                url,
                suffix,
                ids,
                {
                    "admin": dict(
                        writeoff_registry=f"/search?registry=writeoffs&selected={writeoff}",
                        landing="/history",
                        permissions=f"/admin/users/{ids['branch']}?tab=permissions",
                        registry=f"/search?registry=boxes&selected={box}",
                        box=f"/history/box/{box}",
                    ),
                    "branch": dict(
                        packing=f"/packing?box_id={local.id}",
                        shipment=f"/history/shipment/{shipment.id}",
                        manifest=f"/shipments/{shipment.id}",
                    ),
                    "central": dict(
                        packing=f"/central/packing?box_id={central_box.id}",
                        request=f"/history/archive_request/{request}",
                        empty=f"/history/card/{empty.id}",
                        draft=f"/requests/grouped?selected_request={request}",
                        writeoff=f"/history/card_writeoff_request/{writeoff}",
                        review="/writeoff",
                        custody=f"/central/custody?selected_card={empty.id}",
                    ),
                    "archive": dict(
                        incoming=f"/receive?selected_shipment={incoming.id}",
                        processing=f"/requests/archive/grouped?selected_request={submitted}",
                        register="/shipments",
                        search="/search",
                        card=f"/history/card/{card}",
                        receipt=f"/shipments/{shipment.id}",
                        storage=f"/storage?box_id={box}",
                    ),
                },
            )
    finally:
        await engine.dispose()


def test_browser(history_data, postgres_chromium, tmp_path):
    url, suffix, ids, cases = history_data
    out = Path(os.getenv("HISTORY_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    records = []

    def capture(page, name):
        path = out / (name + ".png")
        page.screenshot(path=path, full_page=True)
        with Image.open(path) as png:
            width, height = png.size
        records.append(
            dict(
                path=path.name, width=width, height=height,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                **page.evaluate(
                    "({viewport_width:innerWidth,viewport_height:innerHeight,overflow:document.documentElement.scrollWidth-innerWidth})"
                ),
            )
        )

    def login(role):
        page = postgres_chromium.new_page(viewport=dict(width=1366, height=768))
        _login(page, url, "browser-" + role + "-" + suffix)
        return page

    branch = login("branch")
    admin = login("admin")
    archive = login("archive")
    central = login("central")

    def grant(role):
        admin.goto(url + f"/admin/users/{ids[role]}?tab=permissions")
        form = admin.locator('form[action$="/permissions/history_view"]')
        form.locator("button").click()
        return form

    shipment = url + cases["branch"]["shipment"]
    assert branch.goto(shipment).status == 403
    capture(branch, "denied")
    assert branch.goto(url + cases["branch"]["manifest"]).status == 200
    assert not branch.locator('a[href^="/history/"]').count()
    box_label = branch.locator(".shipment-manifest-group h3").first.inner_text()
    capture(branch, "without-grant")
    expect(grant("branch")).to_contain_text("Назначено")
    capture(admin, "granted")
    assert branch.reload().status == 200
    branch.locator('a[href^="/history/"]').click()
    expect(branch).to_have_url(shipment)
    assert branch.locator('a[href^="/history/box/"]').count() == 0
    expect(branch.locator(".history-row").filter(has_text="Коробка принята")).to_contain_text(box_label)
    expect(branch.locator(".history-row").filter(has_text="Сверка с реестром")).to_contain_text(box_label)
    assert "SECRET-P07" not in branch.content()
    for name in ("card", "box"):
        path = cases["archive"]["card"] if name == "card" else cases["admin"]["box"]
        assert branch.request.get(url + path).status == 404
    assert archive.goto(url + cases["admin"]["box"]).status == 200
    expect(archive.locator(".history-row")).to_have_count(50)
    cursor = archive.locator("#history-more").get_attribute("href")
    assert archive.request.get(url + cases["admin"]["box"] + cursor + "bad").status == 400
    expect(grant("archive")).to_contain_text("Не назначено")
    capture(admin, "revoked")
    archive.locator("#history-more").click()
    expect(archive.locator("#history-feed")).to_have_text("Просмотр истории недоступен")
    assert archive.request.get(url + cases["admin"]["box"] + cursor).status == 403
    assert archive.goto(url + cases["archive"]["receipt"]).status == 200
    assert "Исправить ошибочную приёмку" in archive.content()
    assert "Хронология" not in archive.content()
    capture(archive, "correct-without-grant")
    grant("archive")
    archive.goto(url + cases["admin"]["box"])
    archive.locator("#history-more").click()
    expect(archive.locator('a[href^="/history/card/"]').first).to_be_visible()
    for role, page in dict(admin=admin, central=central, archive=archive, branch=branch).items():
        for key, path in cases[role].items():
            response = page.goto(url + path)
            assert response.status == 200, (key, response.status)
            assert "SECRET-P07" not in page.content() and "Хронология" not in page.content()
            if key == "search":
                page.locator("#search-q").fill("Пациент")
                expect(page.locator('#search-results a[href^="/history/card/"]').first).to_be_visible()
            capture(page, role + "-" + key)
            if key == "box":
                page.locator("#history-more").click()
                expect(page.locator("#history-more")).to_have_count(0)
                assert page.locator(".history-row").count() > 51
                assert page.locator('a[href^="/history/card/"]').count()
                capture(page, "more")
            if key == "storage":
                page.locator('a[href^="/history/box/"]').click()
                page.locator("#history-back").click()
                expect(page).to_have_url(url + path)
    central.goto(url + "/search")
    central.locator("#search-q").fill("Пациент Контрольный")
    result = central.locator('#search-results a[href^="/history/card/"]').first
    result.click(timeout=5000)
    assert central.url.startswith(url + "/history/card/") and "?" not in central.url
    central.locator("#history-back").click()
    expect(central.locator("#search-q")).to_have_value("Пациент Контрольный")
    expect(result).to_be_visible()
    (out / "manifest.json").write_text(json.dumps(records, indent=2))


def capture_viewport(page, path):
    # Capture the actual Chromium surface. Playwright's screenshot clip can
    # offset a scrolled viewport by scrollY * (devicePixelRatio - 1).
    cdp = page.context.new_cdp_session(page)
    try:
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")
        path.write_bytes(b64decode(cdp.send("Page.captureScreenshot")["data"]))
    finally:
        cdp.detach()


def search_clear_geometry(page):
    # elementFromPoint takes viewport coordinates. At 150% the search row
    # can start below the fold. Measure layout at the top as well as after
    # normal vertical scrolling, so scrolling cannot mask a layout defect.
    return page.evaluate("""() => {
        const input = document.getElementById('search-q');
        const clear = document.getElementById('search-clear');
        if (!input || !clear) return {missingInput: !input, missingClear: !clear, ok: false};
        function measure() {
            const field = input.getBoundingClientRect();
            const button = clear.getBoundingClientRect();
            const x = button.left + button.width / 2;
            const y = button.top + button.height / 2;
            const hit = document.elementFromPoint(x, y);
            const checks = {
                visible: !clear.hidden && clear.checkVisibility({visibilityProperty: true, opacityProperty: true}),
                enabled: !clear.matches(':disabled') && clear.tabIndex >= 0,
                size: button.width >= 40 && button.height >= 40,
                separate: button.left >= field.right,
                aligned: button.top >= field.top && button.bottom <= field.bottom,
            };
            return {
                viewport: {width: innerWidth, height: innerHeight, dpr: devicePixelRatio},
                scroll: {x: scrollX, y: scrollY},
                field: field.toJSON(), button: button.toJSON(), center: {x, y},
                centerInViewport: x >= 0 && x < innerWidth && y >= 0 && y < innerHeight,
                inViewport: button.left >= 0 && button.right <= innerWidth &&
                            button.top >= 0 && button.bottom <= innerHeight,
                hit: hit && {tag: hit.localName, id: hit.id, classes: [...hit.classList]},
                reachable: clear.contains(hit), checks,
            };
        }
        const before = measure();
        clear.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
        const after = measure();
        const ok = Object.values(before.checks).every(Boolean) &&
                   Object.values(after.checks).every(Boolean) &&
                   (!before.centerInViewport || before.reachable) &&
                   after.inViewport && after.reachable && before.scroll.x === after.scroll.x;
        return {before, after, ok};
    }""")


def test_search_clear_geometry_guards(postgres_chromium):
    with postgres_chromium.new_page(viewport={"width": 683, "height": 400}) as page:
        page.set_content("""
            <style>
                body { margin: 0; height: 1100px; }
                div { display: flex; gap: 8px; align-items: center; padding-top: 400px; }
                input, button { box-sizing: border-box; height: 40px; width: 40px; }
                input { width: 300px; height: 48px; }
            </style>
            <div><input id="search-q"><button id="search-clear">×</button></div>
        """)
        probe = search_clear_geometry(page)
        assert not probe["before"]["centerInViewport"] and probe["ok"], probe
        # A fixed obstruction must fail even if scrolling moves the button away.
        page.evaluate("window.scrollTo(0, 100)")
        page.add_style_tag(content="body::after {content:''; position:fixed; inset:300px 0 0;}")
        covered = search_clear_geometry(page)
        assert covered["before"]["centerInViewport"] and not covered["before"]["reachable"]
        assert covered["after"]["reachable"] and not covered["ok"], covered
        for style, check in (("width:39px", "size"), ("height:39px", "size"),
                             ("margin-left:-10px", "separate"), ("visibility:hidden", "visible")):
            page.locator("#search-clear").evaluate("(el, style) => el.style.cssText = style", style)
            probe = search_clear_geometry(page)
            assert not probe["after"]["checks"][check] and not probe["ok"], probe


def test_history_q39(history_data, tmp_path):
    url, suffix, ids, cases = history_data
    out = Path(os.getenv("HISTORY_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    metrics = []
    geometry = (
        (AUDIT / "geometry.js.txt").read_text().replace(".filter(e=>", ".filter(e=>e.checkVisibility() && ")
    )
    targets = Path(__file__).with_name("q39_geometry.js").read_text()
    with sync_playwright() as pw:
        for zoom in (100, 125, 150):
            with browser_context(pw, tmp_path / str(zoom), zoom) as context:
                page = context.new_page()
                for role, paths in cases.items():
                    context.clear_cookies()
                    _login(page, url, "browser-" + role + "-" + suffix)
                    if role == "admin" and zoom == 100:
                        page.goto(url + paths["permissions"])
                        page.locator('form[action$="/permissions/history_view"] button').click()
                    for name, path in paths.items():
                        assert page.goto(url + path).status == 200
                        if name == "search":
                            page.locator("#search-q").fill("Пациент")
                            expect(
                                page.locator('#search-results a[href^="/history/card/"]').first
                            ).to_be_visible()
                        for width, height in SIZES:
                            page.set_viewport_size(dict(width=width, height=height))
                            page.evaluate("window.scrollTo(0,0)")
                            if (width, height) == CAPTURES.get(zoom):
                                capture_viewport(page, out / f"{role}-{name}-{zoom}.png")
                            m = page.evaluate(geometry)
                            if name == "search":
                                capture = (width, height, zoom) == (1024, 600, 150)
                                if capture:
                                    capture_viewport(page, out / "search-clear-before.png")
                                probe = search_clear_geometry(page)
                                if capture:
                                    capture_viewport(page, out / "search-clear-after.png")
                                m["clear_geometry"] = probe
                                m["clear_separate"] = probe["ok"]
                                if m["overlap"] or not m["clear_separate"]:
                                    failure = dict(screen=name, role=role, zoom=zoom, width=width, height=height, **m)
                                    diagnostic = json.dumps(failure, ensure_ascii=False, indent=2)
                                    (out / "search-clear-failure.json").write_text(diagnostic)
                                    capture_viewport(page, out / "search-clear-failure.png")
                                    pytest.fail(diagnostic)
                            page.locator(".skip-link").focus()
                            page.keyboard.press("Tab")
                            m["issues"] = page.evaluate(targets)
                            assert (
                                abs(m["dpr"] - zoom / 100) < 0.01 and abs(m["vw"] - width * 100 / zoom) <= 1
                            )
                            metrics.append(
                                dict(screen=name, role=role, zoom=zoom, width=width, height=height, **m)
                            )
                        if name == "search":
                            field = page.locator("#search-q")
                            clear = page.locator("#search-clear")
                            field.focus()
                            page.keyboard.press("Tab")
                            expect(clear).to_be_focused()
                            page.keyboard.press("Enter")
                            expect(field).to_have_value("")
                            expect(field).to_be_focused()
                            expect(clear).to_be_hidden()
    (out / "q39.json").write_text(json.dumps(metrics, indent=2))
    assert len(metrics) == sum(map(len, cases.values())) * 15
    assert not [
        m
        for m in metrics
        if m["overflow"] or m["clip"] or m["overlap"] or m["issues"]
    ][:3]
