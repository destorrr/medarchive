"""P07-06B. Run explicitly on the current head, never against the historical CI schema."""
from base64 import b64decode
import json
import math
import os
import time
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageFilter, ImageStat
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.test_postgresql_ui_browser_workspaces import DATABASE_URL, _login, postgres_browser_server

AUDIT = Path(__file__).resolve().parents[1] / "docs/uat/p07"
SIZES = [(1920, 1080), (1536, 864), (1366, 768), (1280, 720), (1024, 600)]
CAPTURES = {100: (1366, 768), 150: (1024, 600)}
COURIER = "UAT-" + "Т" * 108


@pytest.fixture
async def workspaces(postgres_browser_server):
    url, suffix, target = postgres_browser_server
    assert target
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine) as db:
            ids = {}
            for role in ("admin", "branch", "archive", "central"):
                ids[role] = await db.scalar(text("SELECT id FROM users WHERE username=:u"),
                                            {"u": f"browser-{role}-{suffix}"})
            admin = PostgreSQLAdminService(db)
            for role in ("archive", "central"):
                await admin.set_permission(ids[role], code="dashboard_view", enabled=True, actor_id=ids["admin"])
            await admin.set_permission(ids["archive"], code="placement_correct", enabled=True, actor_id=ids["admin"])
            section = "Q39-" + suffix
            await admin.change_section(actor_id=ids["admin"], action="create", name=section, active=True)
            shelf = await admin.create_shelf(section_name=section, shelf_name="01", actor_id=ids["admin"])
            await admin.create_shelf(section_name=section, shelf_name="02", actor_id=ids["admin"])
            if not await db.scalar(text("SELECT id FROM couriers WHERE full_name=:n AND is_active"), {"n": COURIER}):
                await admin.create_courier(full_name=COURIER, actor_id=ids["admin"])
            flow = PostgreSQLShipmentWorkflow(db)
            archive = await db.scalar(text("SELECT id FROM locations WHERE kind='archive' AND is_active"))
            placed = await flow.create_box(location_id=archive, actor_id=ids["archive"])
            await PostgreSQLArchiveWorkflow(db).place_box(box_id=placed.id, shelf_id=shelf.id, actor_id=ids["archive"])
            branch = await db.scalar(text("""
                SELECT l.id FROM locations l JOIN users u ON u.branch_id=l.branch_id
                WHERE u.id=:u AND l.kind='branch'
            """), {"u": ids["branch"]})
            box = await flow.create_box(location_id=branch, actor_id=ids["branch"], service_year=2024)
            card, _ = await PostgreSQLCardIntakeService(db).register_manual(
                actor_id=ids["branch"], box_id=box.id, card_number=suffix, full_name="Пациент " + "А" * 110,
                birth_date="1983-05-23", phone="+79999990000", confirmed=True,
            )
            assert card
            for role in ("branch", "central"):
                await PostgreSQLGroupedRequests(db).create_draft(actor_id=ids[role], card_ids=[])
            result = url, suffix, str(box.id), str(placed.id)
            await db.commit()
            return result
    finally:
        await engine.dispose()


# Same persistent profile preference and CSS viewport sweep as p07/lab/capture.py.
def browser_context(pw, profile, zoom, timezone_id="Asia/Krasnoyarsk"):
    default = profile / "Default"
    default.mkdir(parents=True)
    (default / "Preferences").write_text(json.dumps({
        "partition": {"default_zoom_level": {"x": math.log(zoom / 100, 1.2)}}
    }))
    width, height = CAPTURES.get(zoom, (1366, 768))
    return pw.chromium.launch_persistent_context(
        profile, channel="chromium", executable_path=os.getenv("MEDARCHIVE_CHROMIUM_EXECUTABLE"),
        headless=True, locale="ru-RU", reduced_motion="reduce",
        timezone_id=timezone_id, device_scale_factor=1, viewport=dict(width=width, height=height),
    )


def screens(box, placed):
    return {
        "branch": {
            "boxes": "/packing", "mixed": "/packing", "contents": f"/packing?box_id={box}",
            "requests": "/requests/grouped", "draft": "/requests/grouped", "transfer": "/transfer", "assigned": "/transfer", "edit": "/transfer",
            "shipments": "/shipments", "receive": "/branch/receive",
        },
        "archive": {
            "home": "/dashboard", "placement": "/placement", "focused": f"/placement?selected_box={placed}",
            "storage": "/storage", "occupancy": "/storage/occupancy?view=table",
            "requests": "/requests/archive/grouped", "receive": "/receive",
            "shipments": "/shipments?register=history", "analytics": "/analytics",
        },
        "central": {
            "home": "/dashboard", "requests": "/requests/grouped", "draft": "/requests/grouped", "custody": "/central/custody",
            "receive": "/central/receive/grouped", "shipments": "/shipments",
            "packing": "/central/packing", "transfer": "/central/transfer", "analytics": "/analytics",
        },
        "admin": {
            "home": "/admin", "users": "/admin/users", "profile": "/admin/users",
            "new": "/admin/users?create=true", "branches": "/admin/branches",
            "couriers": "/admin/couriers", "sections": "/admin/sections", "audit": "/admin/audit",
            "analytics": "/analytics", "storage": "/analytics/storage", "registry": "/analytics/storage?view=table",
        },
    }


def prepare(page, key):
    if key.startswith("archive-"):
        expect(page.locator('[name="qr_payload"], [data-lookup="scan"], [action$="/resolve-qr"]')).to_have_count(0)
        assert "сканир" not in page.locator("main").inner_text().lower()
    if key == "admin-profile":
        page.locator("[data-admin-user] a.btn").first.click()
        page.locator(".admin-v6-tabs").wait_for()
    if key == "archive-placement":
        expect(page.locator('.placement-tabs [aria-current]')).to_contain_text("К размещению")
        page.locator('.placement-tabs a[href$="move"]').click()
        # The Q39 fixture has an empty, unreserved box. Correction must not be offered.
        expect(page.locator('form[action="/placement/correct-box"]')).to_have_count(0)
        expect(page.locator('form[action="/placement/move-box"]')).to_have_count(1)
    if key == "branch-mixed":
        page.locator('[name="packing_mode"]').select_option("mixed")
    if key in ("central-draft", "branch-draft"):
        page.locator("tbody a.btn").first.click()
        page.locator("#co-search-toggle").wait_for()
    if key in ("branch-assigned", "branch-edit"):
        page.locator("[data-assignment-choice]").first.check()
        page.locator("#batch-courier").select_option(label=COURIER)
        page.locator("[data-assign-courier]").click()
        assert COURIER in page.locator("[data-assignment-summary]").inner_text()
        if key == "branch-edit":
            page.get_by_role("button", name="Изменить выбор").click()
            assert COURIER in page.locator("#selected-courier").inner_text()


def rectangles(page, selector):
    # Read the row in a single frame, before scroll anchoring can move it.
    return page.locator(selector).evaluate_all(
        "elements => elements.map(el => el.getBoundingClientRect().toJSON())"
    )


def check_components(page, key):
    if key in ("branch-requests", "central-requests"):
        for selector in ('.ma-filters a', 'tbody a.btn'):
            target = page.locator(selector).first
            assert target.is_visible()
            assert target.evaluate("""el => {
                const range = document.createRange();
                range.selectNodeContents(el);
                return range.getClientRects().length === 1;
            }""")
    if key == "archive-placement":
        trigger = page.locator('tr [popovertarget]')
        trigger.click()
        links = page.locator('tr .placement-menu:popover-open .ma-print-actions a')
        expect(links.first).to_be_visible()
        assert links.count() == 2 and all(link.is_visible() for link in links.all())
        links.first.focus()
        page.keyboard.press("Tab")
        assert links.last.evaluate("e => e === document.activeElement && e.matches(':focus-visible')")
        page.keyboard.press("Shift+Tab")
        assert links.first.evaluate("e => e === document.activeElement && e.matches(':focus-visible')")
        page.keyboard.press("Escape")
        expect(page.locator('.placement-menu:popover-open')).to_have_count(0)
        page.evaluate("document.activeElement.blur(); window.scrollTo(0,0)")
    if key in ("branch-transfer", "branch-assigned", "branch-edit"):
        assert page.locator("#batch-courier").is_visible()
        assert COURIER in page.locator("#batch-courier").inner_text()
        assign = page.locator("[data-assign-courier]")
        assert assign.is_visible()
        a, b = rectangles(page, "#batch-courier, [data-assign-courier]")
        if b["x"] > a["x"]:
            assert abs(a["y"] - b["y"]) <= 1
    if key == "branch-mixed":
        field = page.locator('[name="service_year"]')
        assert field.is_hidden() and field.is_disabled()
        assert page.locator(".branch-create button").is_visible()
    if key == "branch-boxes":
        year = page.locator('.branch-create input[name="service_year"]')
        a, b, c = rectangles(page, ".branch-create select, .branch-create input:visible, .branch-create button")
        assert all(abs(rect["height"] - 40) <= 1 for rect in (a, b, c))
        assert abs(a["y"] - b["y"]) <= 1 or b["y"] >= a["y"] + a["height"]
        if page.locator(".branch-create").bounding_box()["width"] >= 544:
            assert abs(a["y"] - b["y"]) <= 1
        if c["x"] > b["x"]:
            assert abs(b["y"] - c["y"]) <= 1
        assert not page.locator("#year-hint").count() and not year.get_attribute("aria-describedby")
        assert page.locator(".branch-create option").all_text_contents() == ["В АРХИВ", "В ЦЕНТРАЛЬНЫЙ ОФИС"]
    if key.startswith("admin-") or key in ("archive-home", "central-home", "archive-analytics", "central-analytics"):
        link = page.locator(".workspace-account a")
        assert link.is_visible()
        link.hover()
        expect(link).to_have_css("color", "rgb(183, 244, 250)")
        page.mouse.move(0, 0)


def settled_size(page, cdp, zoom):
    """Wait for DOM layout and CDP device bounds to agree across frames."""
    width, height = CAPTURES[zoom]
    previous = None
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        layout = page.evaluate("""async () => {
            await document.fonts.ready;
            await new Promise(requestAnimationFrame);
            const root = document.documentElement;
            return [innerWidth, innerHeight, devicePixelRatio, root.scrollWidth,
                    root.scrollHeight, document.body.getBoundingClientRect().height];
        }""")
        vw, vh, scale, sw, sh, _ = layout
        metrics = cdp.send("Page.getLayoutMetrics")
        size = metrics["contentSize"]
        viewport = metrics["layoutViewport"]
        assert (viewport["clientWidth"], viewport["clientHeight"]) == (width, height)
        assert abs(scale - zoom / 100) < .01
        assert abs(vw * scale - width) <= 1 and abs(vh * scale - height) <= 1
        # DOM scroll sizes are integer CSS pixels. Never use them as a crop.
        matches = abs(sw * scale - size["width"]) <= scale and abs(sh * scale - size["height"]) <= scale
        if matches and previous == (layout, size):
            return size
        previous = (layout, size) if matches else None
    raise AssertionError(("Unstable screenshot geometry", layout, size))


def screenshot(page, path, zoom):
    # Playwright full_page clips at CSS pixels under native Chromium zoom.
    # Capture the entire document in device pixels, including any overflow.
    cdp = page.context.new_cdp_session(page)
    try:
        page.evaluate("window.scrollTo(0, 0)")
        size = settled_size(page, cdp, zoom)
        cdp.send("DOM.enable")
        cdp.send("CSS.enable")
        root = cdp.send("DOM.getDocument")["root"]["nodeId"]
        heading = cdp.send("DOM.querySelector", {"nodeId": root, "selector": "main h1"})
        fonts = cdp.send("CSS.getPlatformFontsForNode", heading)["fonts"]
        assert {font["familyName"] for font in fonts} == {"Liberation Sans"}, fonts
        # For a document exactly filling the viewport, capture its surface
        # directly. Beyond-viewport emulation can re-evaluate media queries.
        options = {}
        if (size["width"], size["height"]) != CAPTURES[zoom]:
            options = {"clip": dict(size, scale=1), "captureBeyondViewport": True}
        data = cdp.send("Page.captureScreenshot", options)
        assert cdp.send("Page.getLayoutMetrics")["contentSize"] == size
        path.write_bytes(b64decode(data["data"]))
        with Image.open(path) as png:
            assert png.size == (size["width"], size["height"])
    finally:
        cdp.detach()


def test_stale_content_size_is_not_accepted():
    """Replay the CI mismatch even on hosts where Chromium settles immediately."""
    class Page:
        def evaluate(self, script):
            return [1366, 768, 1, 1366, 768, 768]

    class Metrics:
        def __init__(self):
            self.heights = [864, 864, 768, 768]

        def send(self, method):
            assert method == "Page.getLayoutMetrics"
            return {
                "layoutViewport": {"clientWidth": 1366, "clientHeight": 768},
                "contentSize": {"width": 1366, "height": self.heights.pop(0)},
            }

    cdp = Metrics()
    assert settled_size(Page(), cdp, 100)["height"] == 768
    assert not cdp.heights


def test_capture_after_resize(tmp_path):
    """A previous 864px viewport must not pad a 768px page or truncate a tall one."""
    with sync_playwright() as pw, browser_context(pw, tmp_path / "resize", 100) as context:
        page = context.pages[0]
        page.set_content("""<!doctype html><style>
          body {margin:0;min-height:100vh;font-family:Arial,sans-serif} h1 {margin:0}
        </style><main><h1>Заявки на карты из архива</h1></main>""")
        for content, expected in ((0, 768), (1040, 1040), (0, 768)):
            page.set_viewport_size(dict(width=1536, height=864))
            page.evaluate("h => document.querySelector('main').style.height = h + 'px'", content)
            assert page.evaluate("innerHeight") == 864
            page.set_viewport_size(dict(width=1366, height=768))
            path = tmp_path / "resize.png"
            screenshot(page, path, 100)
            with Image.open(path) as png:
                assert png.size == (1366, expected)


# Q39 has its own empty database. Keep visible login, shelf and card values stable.
@pytest.mark.parametrize("postgres_browser_server", ["000000000039"], indirect=True)
def test_q39(workspaces, tmp_path):
    url, suffix, box, placed = workspaces
    out = Path(os.environ.get("MEDARCHIVE_Q39_ARTIFACTS", tmp_path / "q39"))
    out.mkdir(parents=True, exist_ok=True)
    geometry = (AUDIT / "geometry.js.txt").read_text()
    # Chromium can report nonzero rects for descendants of closed details.
    # Preserve the historical probe on disk. Measure only painted controls.
    assert geometry.count(".filter(e=>") == 1
    geometry = geometry.replace(".filter(e=>", ".filter(e=>e.checkVisibility() && ")
    targets = Path(__file__).with_name("q39_geometry.js").read_text()
    failures, events = [], []
    cases = screens(box, placed)
    rows = 0

    def unexpected_dialog(dialog):
        events.append(dialog.type)
        dialog.dismiss()

    with sync_playwright() as pw, (out / "matrix.jsonl").open("w") as log:
        for zoom in (100, 125, 150):
            with browser_context(pw, tmp_path / str(zoom), zoom) as context:
                page = context.pages[0]
                page.set_default_timeout(7000)
                context.on("dialog", unexpected_dialog)
                context.on("weberror", lambda error: events.append(str(error.error)))
                for role, paths in cases.items():
                    context.clear_cookies()
                    _login(page, url, f"browser-{role}-{suffix}")
                    for name, path in paths.items():
                        key = f"{role}-{name}"
                        response = page.goto(url + path)
                        assert response.status == 200 and page.url == url + path, (key, page.url)
                        assert page.locator("main h1").first.is_visible(), key
                        prepare(page, key)
                        page.mouse.move(0, 0)
                        page.evaluate("window.scrollTo(0,0)")
                        if zoom in CAPTURES:
                            # A new page inherits the fixed context viewport, with no
                            # previous resize, focus traversal or scroll position.
                            with context.new_page() as visual:
                                response = visual.goto(url + path)
                                assert response.status == 200 and visual.url == url + path
                                prepare(visual, key)
                                visual.mouse.move(0, 0)
                                if key in ("branch-requests", "central-requests"):
                                    expect(visual.locator("tbody tr")).to_have_count(1)
                                    expect(visual.locator("tbody .co-tag")).to_have_text("Черновик")
                                screenshot(visual, out / f"{key}-{zoom}.png", zoom)
                        for width, height in SIZES:
                            page.set_viewport_size(dict(width=width, height=height))
                            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")
                            check_components(page, key)
                            page.evaluate("window.scrollTo(0,0)")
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
                            rows += 1
                            if issues or metrics["overflow"] or metrics["overlap"] or metrics["clip"]:
                                failures.append(row)
    assert rows == 15 * 39
    assert not events, events
    assert not failures, failures[:3]
    compare_visuals(out)


def compare_visuals(out):
    # Compare real renders. Blur text antialiasing and tolerate dynamic dates,
    # synthetic IDs and per-platform font metrics. Geometry has separate gates.
    for key in ("branch-boxes", "branch-requests", "central-requests", "archive-placement", "admin-home"):
        filename = f"{key}-100.png"
        # F16: an empty, unreserved box has no exceptional correction form.
        baseline = AUDIT.parent / "p08-fix-03" if key == "archive-placement" else AUDIT / "design-system/after"
        with Image.open(baseline / filename) as ref, Image.open(out / filename) as current:
            assert current.width == ref.width == 1366
            assert abs(current.height - ref.height) <= 48, key
            diff = ImageChops.difference(
                ref.convert("RGB").filter(ImageFilter.GaussianBlur(2)),
                current.convert("RGB").filter(ImageFilter.GaussianBlur(2)),
            )
            error = max(ImageStat.Stat(diff).mean)
            assert error < 4, (key, error)
