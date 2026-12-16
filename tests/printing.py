"""P07-06D, explicitly run on a disposable migrated PostgreSQL database."""
from datetime import date
import json
import os
from pathlib import Path

import pymupdf as pdf
import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.q39_workspaces import SIZES, browser_context
from tests.test_postgresql_ui_browser_workspaces import DATABASE_URL, _login, postgres_browser_server


@pytest.fixture
async def boxes(postgres_browser_server):
    url, suffix, active = postgres_browser_server
    assert active
    engine = create_async_engine(DATABASE_URL)
    samples = {}
    try:
        async with AsyncSession(engine) as db:
            flow = PostgreSQLShipmentWorkflow(db)
            for role, size, year in (("branch", 0, 2022), ("branch", 1, 2022),
                                     ("branch", 18, 2022), ("branch", 72, None),
                                     ("archive", 2, None), ("central", 2, None)):
                actor, location, branch = (await db.execute(text("""
                    SELECT u.id,l.id,u.branch_id FROM users u JOIN locations l
                    ON l.kind=u.role AND l.branch_id IS NOT DISTINCT FROM u.branch_id
                    WHERE u.username=:username AND l.is_active
                """), {"username": f"browser-{role}-{suffix}"})).one()
                if branch:
                    origin = branch
                first = 501 if size >= 18 else 801 + len(samples) * 10
                cards = [Card(service_year=year or 2020 + i % 2, card_number=f"P07-{first+i}-" + "X"*24,
                              full_name="Синтетический Пациент " + "А"*115,
                              date_of_birth=date(1983, 5, 23), origin_branch_id=origin,
                              current_location_id=location, status="active") for i in range(size)]
                db.add_all(cards)
                await db.flush()
                box = await flow.create_box(location_id=location, actor_id=actor,
                                            card_ids=[c.id for c in cards], service_year=year)
                samples[role, size] = f"{url}/boxes/{box.id}"
            await db.commit()
    finally:
        await engine.dispose()
    return samples


def output(tmp_path):
    directory = Path(os.environ.get("MEDARCHIVE_PRINT_ARTIFACTS", tmp_path))
    directory.mkdir(exist_ok=True, parents=True)
    return directory


def preview(page, path):
    response = page.goto(path)
    assert response.status == 200 and "no-store" in response.headers["cache-control"]
    page.evaluate("() => { window.calls = 0; window.print = () => window.calls++; }")
    expect(page.locator("#print")).to_be_enabled()


def compact(value):
    return "".join(value.split())


def verify_grid(page, rows, width, height):
    # Chromium draws thin filled rectangles, plus a stroked rectangle for the corner cell.
    lines = page.get_drawings(extended=True)
    clip = next(item["scissor"] for item in lines if item["type"] == "clip")
    edges = [item["rect"] for item in lines if item["type"] == "f"]
    vertical = [r for r in edges if r.width < 2]
    horizontal = [r for r in edges if r.height < 2]
    left, right = min(r.x0 for r in edges), max(r.x1 for r in edges)
    if not rows:
        corner = next(item for item in lines if item["type"] == "s")
        left = corner["rect"].x0 - corner["width"] / 2
    top, bottom = min(r.y0 for r in edges), max(r.y1 for r in edges)
    assert 42 <= left < right <= page.rect.width - 42
    assert 42 <= top < bottom <= page.rect.height - 42
    assert clip.x0 < left and right < clip.x1 and clip.y0 <= top and bottom <= clip.y1
    assert abs(right - left - width) < 2 and abs(bottom - top - height) < 2
    xs = sorted({round((r.x0+r.x1)/2, 2) for r in vertical})
    if not rows:
        xs = [corner["rect"].x0, corner["rect"].x1, *xs]
    ys = sorted({round((r.y0+r.y1)/2, 2) for r in horizontal})
    assert len(xs) == 4 and len(ys) == rows + 2, (xs, ys)
    # Check every pixel along each rule at 216 dpi, including the four outer edges.
    pix = page.get_pixmap(matrix=pdf.Matrix(3, 3), colorspace=pdf.csGRAY)
    data = pix.samples_mv
    for x in xs:
        for y in range(round(3*top)+1, round(3*bottom)-1):
            start = y * pix.stride + round(3*x)
            assert min(data[start-2:start+2]) < 100, (x, y)
    for y in ys:
        for x in range(round(3*left)+1, round(3*right)-1):
            start = round(3*y) * pix.stride + x
            assert min(data[start-2*pix.stride:start+2*pix.stride:pix.stride]) < 100, (x, y)
    for x0, y0, x1, y1, word, *_ in page.get_text("words"):
        if top <= (y0+y1)/2 <= bottom:
            assert any(a < x0 < x1 < b for a, b in zip(xs, xs[1:])), word
            assert any(a <= y0 < y1 <= b for a, b in zip(ys, ys[1:])), word
    return [round(left, 2), round(right, 2), round(clip.x1, 2)]


def capture(page, out, key, scale=1):
    sections = page.locator("section").evaluate_all("""pages => pages.map(section => {
        const table = section.querySelector('table');
        const ratio = section.getBoundingClientRect().width / (180 * 96 / 25.4);
        const box = table?.getBoundingClientRect();
        return {text: section.textContent, rows: table?.tBodies[0].rows.length,
                width: box?.width / ratio, height: box?.height / ratio};
    })""")
    requests = []

    def record(request):
        requests.append(request.url)

    page.on("request", record)
    calls = page.evaluate("window.calls")
    page.locator("#print").evaluate("b => { b.click(); b.click(); }")
    expect(page.locator("body")).to_have_class("ma-design verified")
    assert page.evaluate("window.calls") == calls + 1 and requests == [page.url]
    page.remove_listener("request", record)
    file = out / (key + ".pdf")
    page.pdf(path=file, prefer_css_page_size=True, scale=scale)
    expect(page.locator("#print")).to_be_enabled()
    report = []
    with pdf.open(file) as doc:
        assert len(doc) == len(sections)
        for index, (sheet, expected) in enumerate(zip(doc, sections), 1):
            sheet.get_pixmap(matrix=pdf.Matrix(2, 2)).save(out / f"{key}-p{index}.png")
            assert abs(sheet.rect.width - 595) < 1 and abs(sheet.rect.height - 842) < 1
            text = compact(sheet.get_text())
            assert text and text == compact(expected["text"]), (key, index, text[:80])
            assert all(x >= 42 and y >= 42 and r <= sheet.rect.width-42 and b <= sheet.rect.height-42
                       for x, y, r, b, *_ in sheet.get_text("words"))
            metrics = {"page": index}
            if expected.get("rows") is not None:
                factor = .75 * min(1, scale)
                metrics["rows"] = expected["rows"]
                metrics["left_right_clip_pt"] = verify_grid(
                    sheet, expected["rows"], expected["width"] * factor, expected["height"] * factor)
            report.append(metrics)
    return report


def matrix(page, zoom, out, form):
    result = []
    for width, height in SIZES:
        page.set_viewport_size(dict(width=width, height=height))
        page.click("#fit")
        info = page.evaluate("""() => {
            const rect = el => el.getBoundingClientRect();
            const sheet = rect(document.querySelector('.frame'));
            const buttons = Array.from(document.querySelectorAll('nav a, nav button')).map(rect);
            const overlap = buttons.some((a,i) => buttons.slice(i+1).some(b =>
                a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom));
            const main = document.querySelector('main');
            return {dpr: devicePixelRatio, width: sheet.width, height: sheet.height, overlap,
                fits: sheet.bottom <= innerHeight+1 && sheet.right <= innerWidth+1 &&
                      buttons.every(b=> b.left>=0 && b.right<=innerWidth && b.bottom<=rect(main).top+1),
                overflow: document.documentElement.scrollWidth > innerWidth || main.scrollWidth > main.clientWidth+1};
        }""")
        assert abs(info["dpr"] - zoom / 100) < .01
        assert info["fits"] and not info["overlap"] and not info["overflow"], info
        assert abs(info["width"]/info["height"] - 210/297) < .001
        key = f"{form}-{width}x{height}-{zoom}"
        page.screenshot(path=out / (key + ".png"))
        result.append(dict(key=key, **info))
    return result


def test_printing(boxes, postgres_browser_server, tmp_path):
    url, suffix, _ = postgres_browser_server
    out = output(tmp_path)
    metrics, screens = {}, []
    with sync_playwright() as pw:
        for zoom in (100, 125, 150):
            ctx = browser_context(pw, tmp_path / str(zoom), zoom)
            page = ctx.pages[0]
            _login(page, url, f"browser-branch-{suffix}")
            for form in ("register", "label"):
                for size in ((0, 1, 72, 18) if zoom == 100 else (18,)):
                    preview(page, boxes["branch", size] + "/" + form)
                    key = f"{form}-{size}"
                    if form == "register":
                        numbers = page.locator("tbody td:nth-child(2)").all_text_contents()
                        assert len(numbers) == len(set(numbers)) == size
                        expect(page.locator("strong")).to_have_text(f"Всего карт — {size}")
                    else:
                        assert "Пациент" not in page.content()
                    if zoom == 100:
                        if size == 72:
                            page.set_viewport_size(dict(width=1366, height=768))
                            page.click("#fit")
                            page.screenshot(path=out / f"{key}.png")
                        metrics[key] = capture(page, out, key)
                        if size in (18, 72) and form == "register":
                            assert len(metrics[key]) < {18: 3, 72: 9}[size]
                            assert metrics[key][-1]["rows"] > 1
                        else:
                            assert len(metrics[key]) == 1
                    if size == 18:
                        screens.extend(matrix(page, zoom, out, form))
                        for _ in range(5):
                            page.click("#plus")
                        if form == "label":
                            expect(page.locator("main h1")).to_be_in_viewport()
                        page.screenshot(path=out / f"{form}-read-{zoom}.png")
                        assert page.locator(".frame").first.bounding_box()["width"] > screens[-1]["width"]
                        metrics[f"{key}-zoom{zoom}"] = capture(page, out, f"{key}-zoom{zoom}")
                        if zoom == 100:
                            assert metrics[key] == metrics[f"{key}-zoom{zoom}"]
                            for factor in (.8, 1.25):
                                name = f"{key}-print{int(factor*100)}"
                                metrics[name] = capture(page, out, name, factor)
                        page.click("#minus")
                        page.click("#fit")
            ctx.close()
    assert len(screens) == 30
    (out / "metrics.json").write_text(json.dumps(dict(documents=metrics, screens=screens), indent=2))


@pytest.fixture
async def received(boxes, postgres_browser_server):
    """Initial boxes retain their branch and year after physical transfer."""
    url, suffix, _ = postgres_browser_server
    engine = create_async_engine(DATABASE_URL)
    initial = {}
    try:
        async with AsyncSession(engine) as db:
            flow = PostgreSQLShipmentWorkflow(db)
            ids = {role: await db.scalar(text("select id from users where username=:name"),
                                         {"name": f"browser-{role}-{suffix}"})
                   for role in ("branch", "admin", "archive", "central")}
            courier = await PostgreSQLAdminService(db).create_courier(
                full_name="Курьер печати " + suffix, actor_id=ids["admin"])
            branch = await db.scalar(text("select branch_id from users where id=:u"), {"u": ids["branch"]})
            locations = {role: await db.scalar(text("""
                select id from locations where kind=:kind and is_active
                and (kind!='branch' or branch_id=:branch)
            """), {"kind": kind, "branch": branch}) for role, kind in
                [("central", "central_office"), ("archive", "archive"), ("branch", "branch")]}
            for year, destination in [(2023, "central"), (2024, "archive")]:
                card = Card(service_year=year, card_number="COPY", full_name="Одинаковое Имя",
                            date_of_birth=date(1983, 5, 23), origin_branch_id=branch,
                            current_location_id=locations["branch"], status="active")
                db.add(card)
                await db.flush()
                box = await flow.create_box(location_id=locations["branch"], actor_id=ids["branch"],
                                            card_ids=[card.id], service_year=year)
                for src, dst in [("branch", "central"), ("central", "archive")]:
                    draft = await flow.create_draft(from_location_id=locations[src], to_location_id=locations[dst],
                                                    issued_by=ids[src], courier_id=courier.id)
                    await flow.add_box(shipment_id=draft.id, box_id=box.id, actor_id=ids[src])
                    await flow.hand_over(shipment_id=draft.id, actor_id=ids[src])
                    assert (await flow.receive_box(shipment_id=draft.id, box_id=box.id,
                                                   actor_id=ids[dst], actual_count=1))["accepted"]
                    if dst == destination:
                        break
                initial[destination] = (f"{url}/boxes/{box.id}", year)
            await db.commit()
    finally:
        await engine.dispose()
    return initial


def test_scope_and_freshness(boxes, received, postgres_browser_server, tmp_path):
    url, suffix, _ = postgres_browser_server
    out = output(tmp_path)
    branch = boxes["branch", 0]
    with sync_playwright() as pw:
        ctx = browser_context(pw, tmp_path / "roles", 100)
        page = ctx.pages[0]
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        for role in ("central", "archive", "admin", "branch"):
            ctx.clear_cookies()
            _login(page, url, f"browser-{role}-{suffix}")
            box = boxes.get((role, 2), branch)
            if role != "branch":
                assert page.request.get(branch + "/register").status == 403
            if role == "admin":
                preview(page, boxes["branch", 72] + "/label")
                assert "Пациент" not in page.content()
                assert page.request.get(boxes["branch", 72] + "/register").status == 403
            if role in ("archive", "central"):
                assert page.request.get(branch + "/label").status == 403
            for form in (("label",) if role == "admin" else ("label", "register")):
                if role in received:
                    initial, year = received[role]
                    preview(page, initial + "/" + form)
                    expect(page.locator(".heading")).to_contain_text("Browser Test Branch")
                    link = page.locator("nav a").get_attribute("href")
                    assert initial.split("/")[-1] in link
                    assert page.request.get(url + link, max_redirects=0).status == 200
                    expect(page.locator(".heading")).to_contain_text(str(year))
                    page.click("#print")
                    expect(page.locator("body")).to_have_class("ma-design verified")
                    page.evaluate("window.dispatchEvent(new Event('afterprint'))")
                preview(page, box + "/" + form)
                back = page.locator("nav a").get_attribute("href")
                assert box.split("/")[-1] in back
                assert page.request.get(url + back, max_redirects=0).status == 200
                page.click("#print")
                expect(page.locator("body")).to_have_class("ma-design verified")
                assert page.evaluate("window.calls") == 1
                page.evaluate("window.dispatchEvent(new Event('afterprint'))")

        # A browser menu print without validation cannot expose the document.
        with pdf.open(stream=page.pdf(prefer_css_page_size=True), filetype="pdf") as unchecked:
            assert not any(sheet.get_text().strip() for sheet in unchecked)
        register = page
        label = ctx.new_page()
        preview(label, branch + "/label")
        expect(register.locator("strong")).to_have_text("Всего карт — 0")
        # A real packing command in another tab invalidates BOTH already opened forms.
        response = page.request.post(url + "/packing/scan-card", max_redirects=0, form={
            "box_id": branch.split("/")[-1],
            "qr_payload": json.dumps(dict(version=1, card_number="LATE", full_name="Тест Изменение",
                                         birth_date="1980-01-01"), ensure_ascii=False),
        })
        assert response.status == 303
        for tab, form in ((register, "register"), (label, "label")):
            calls = tab.evaluate("window.calls")
            tab.click("#print")
            expect(tab.get_by_role("alert")).to_contain_text("Данные изменились")
            assert tab.evaluate("window.calls") == calls
            tab.screenshot(path=out / f"{form}-changed.png")
            if form == "register":
                expect(tab.locator("strong")).to_have_text("Всего карт — 1")
                expect(tab.locator("tbody")).to_contain_text("LATE")
            else:
                assert "LATE" not in tab.content()
            tab.click("#print")
            expect(tab.locator("body")).to_have_class("ma-design verified")
            assert tab.evaluate("window.calls") == calls + 1
            tab.evaluate("window.dispatchEvent(new Event('afterprint'))")
            tab.route(tab.url, lambda route: route.fulfill(status=500), times=1)
            tab.click("#print")
            expect(tab.get_by_role("alert")).to_contain_text("Проверьте соединение")
            assert tab.evaluate("window.calls") == calls + 1
            tab.route(tab.url, lambda route: route.abort(), times=1)
            with tab.expect_event("requestfailed") as failure:
                tab.click("#print")
            assert failure.value.url == tab.url
            expect(tab.get_by_role("alert")).to_contain_text("Проверьте соединение")
            expect(tab.locator("#print")).to_be_enabled()
            assert tab.evaluate("window.calls") == calls + 1
            tab.screenshot(path=out / f"{form}-offline.png")
        ctx.clear_cookies()
        _login(ctx.new_page(), url, f"browser-archive-{suffix}")
        for tab, form in ((register, "register"), (label, "label")):
            tab.keyboard.press("Control+p")
            expect(tab.get_by_role("alert")).to_contain_text("недоступен")
            expect(tab.locator("#print")).to_be_disabled()
            expect(tab.locator("article, template")).to_have_count(0)
            tab.screenshot(path=out / f"{form}-denied.png")
        assert not errors
        ctx.close()
