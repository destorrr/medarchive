"""Real Chromium checks for PostgreSQL operational workspaces.

The test uses the disposable PostgreSQL service configured by CI and logs in
through the same browser flow as an employee. It deliberately checks each role
against its own page set rather than rendering templates in isolation.
"""
import os
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen
import uuid

import pytest
from playwright.sync_api import sync_playwright
from sqlalchemy import text, update

from medarchive.adapters.postgresql.models import Branch, Location, User
from medarchive.config import Config
from medarchive.dependencies import get_pg_database
from medarchive.main import create_app
from medarchive.services.auth_service import AuthService


DATABASE_URL = os.getenv("MEDARCHIVE_DATABASE_URL")
PASSWORD = "Browser-UI-2026"


@pytest.fixture
async def postgres_browser_server(request):
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    secret = "postgres-browser-ui-test-secret-key"
    config = Config(
        database_url=DATABASE_URL,
        postgres_enabled=True,
        auth_backend="postgresql",
        secret_key=secret,
    )
    # Initialize the process-local database/auth dependencies before seeding.
    create_app(config)
    database = await get_pg_database()
    branch_id = uuid.uuid4()
    branch = Branch(
        id=branch_id,
        code=f"BR-{uuid.uuid4().hex[:12]}",
        name="Browser Test Branch",
        is_active=True,
    )
    branch_location = Location(
        id=uuid.uuid4(),
        kind="branch",
        branch_id=branch_id,
        name="Browser Test Branch",
        is_active=True,
    )
    auth = AuthService(secret_key=secret)
    credentials = [
        ("browser-admin", "admin", None),
        ("browser-branch", "branch", branch_id),
        ("browser-archive", "archive", None),
        ("browser-central", "central_office", None),
        ("browser-viewer", "viewer", None),
    ]
    suffix = getattr(request, "param", None) or uuid.uuid4().hex[:12]
    users = [
        User(
            id=uuid.uuid4(),
            username=f"{username}-{suffix}",
            password_hash=auth.hash_password(PASSWORD),
            full_name=f"Browser {role}",
            role=role,
            branch_id=user_branch_id,
            is_active=True,
        )
        for username, role, user_branch_id in credentials
    ]
    async with database.session_factory() as session:
        target = bool(await session.scalar(text(
            "SELECT to_regclass('public.grouped_fulfillment_courier_snapshot') IS NOT NULL"
        )))
        if target:
            users = [user for user in users if user.role != "viewer"]
        session.add_all([branch, branch_location])
        for kind, name in (("archive", "Архив"), ("central_office", "Центральный офис")):
            existing = await session.scalar(text("SELECT is_active FROM locations WHERE kind=:kind"), {"kind": kind})
            if existing is None:
                session.add(Location(kind=kind, name=name, is_active=True))
            elif not existing:
                raise RuntimeError(f"Browser fixture requires active {kind}")
        # The system-unit assignment trigger requires persisted locations.
        await session.flush()
        session.add_all(users)
        if target and request.node.name == "test_postgresql_role_workspaces_render_responsively_in_chromium":
            from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
            await session.flush()
            for employee in users[1:]:
                await PostgreSQLAdminService(session).set_permission(
                    employee.id, code="history_view", enabled=True, actor_id=users[0].id)
        await session.commit()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update({
        "MEDARCHIVE_DATABASE_URL": DATABASE_URL,
        "MEDARCHIVE_POSTGRES_ENABLED": "true",
        "MEDARCHIVE_AUTH_BACKEND": "postgresql",
        "MEDARCHIVE_SECRET_KEY": secret,
        "MEDARCHIVE_ENVIRONMENT": "test",
        "MEDARCHIVE_COOKIE_SECURE": "false",
    })
    process = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "medarchive.main:create_app",
            "--factory", "--host", "127.0.0.1", "--port", str(port),
            "--log-level", "warning",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("PostgreSQL browser app exited before startup")
            try:
                with urlopen(f"{base_url}/login", timeout=1) as response:
                    if response.status == 200:
                        break
            except (OSError, URLError):
                time.sleep(0.2)
        else:
            raise RuntimeError("PostgreSQL browser app did not start in 30 seconds")
        yield base_url, suffix, target
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        async with database.session_factory() as session:
            # Successful browser logins now have immutable audit references.
            # Preserve synthetic identities; disable them and their test branch.
            await session.execute(update(User).where(User.id.in_([u.id for u in users])).values(is_active=False))
            await session.execute(update(Location).where(Location.id == branch_location.id).values(is_active=False))
            await session.execute(update(Branch).where(Branch.id == branch_id).values(is_active=False))
            await session.commit()


@pytest.fixture
def postgres_chromium():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.getenv("MEDARCHIVE_CHROMIUM_EXECUTABLE")
        )
        yield browser
        browser.close()


def _login(page, base_url, username):
    page.goto(f"{base_url}/login")
    page.locator("#username").fill(username)
    page.locator("#password").fill(PASSWORD)
    page.get_by_role("button", name="Войти").click()
    page.wait_for_url(lambda url: "/login" not in url)


def _assert_page_responsive_and_labeled(page, base_url, path):
    response = page.goto(f"{base_url}{path}")
    assert response is not None and response.status == 200, path
    assert page.locator("main").count() == 1, path
    document_semantics = page.evaluate("""() => {
      const visible = (el) => {
        const style = getComputedStyle(el);
        const collapsed = Array.from(document.querySelectorAll('details:not([open])'))
          .some(details => details.contains(el) && !details.querySelector(':scope > summary')?.contains(el));
        return !collapsed && style.display !== "none" && style.visibility !== "hidden"
          && el.getClientRects().length > 0;
      };
      const main = document.querySelector("main");
      const headings = Array.from(document.querySelectorAll("h1"))
        .filter(visible).map((el) => ({text: (el.innerText || "").trim(),
          insideMain: Boolean(main && main.contains(el))}));
      const namedComplementary = Array.from(document.querySelectorAll("aside"))
        .filter((el) => visible(el) && (el.getAttribute("aria-label")
          || el.getAttribute("aria-labelledby")));
      const primaryNavigation = Array.from(document.querySelectorAll(".sidebar nav"))
        .filter(visible);
      const namedPrimaryNavigation = primaryNavigation.filter((el) =>
        el.getAttribute("aria-label") || el.getAttribute("aria-labelledby"));
      return {
        language: document.documentElement.getAttribute("lang"),
        title: document.title.trim(),
        mainCount: document.querySelectorAll("main").length,
        mainHasSkipTarget: Boolean(main && main.id === "main-content"),
        h1: headings,
        namedComplementaryCount: namedComplementary.length,
        primaryNavigationCount: primaryNavigation.length,
        namedPrimaryNavigationCount: namedPrimaryNavigation.length
      };
    }""")
    assert document_semantics["language"], (path, "document language is missing")
    assert document_semantics["title"], (path, "document title is empty")
    assert document_semantics["mainCount"] == 1 and document_semantics["mainHasSkipTarget"], (
        path, "main landmark or skip-link target is invalid", document_semantics
    )
    assert len(document_semantics["h1"]) == 1 and document_semantics["h1"][0]["insideMain"] \
        and document_semantics["h1"][0]["text"], (
            path, "page must have exactly one visible, non-empty h1 inside main",
            document_semantics["h1"],
        )
    assert document_semantics["namedComplementaryCount"] == 1, (
        path, "sidebar complementary landmark must have an accessible name",
        document_semantics,
    )
    assert document_semantics["primaryNavigationCount"] == 1 \
        and document_semantics["namedPrimaryNavigationCount"] == 1, (
            path, "sidebar primary navigation must have exactly one accessible name",
            document_semantics,
        )
    for width in (320, 390, 768, 1024, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(50)
        dimensions = page.evaluate(
            "() => ({viewport: innerWidth, document: document.documentElement.scrollWidth})"
        )
        assert dimensions["document"] <= dimensions["viewport"], (path, width, dimensions)
    labels_are_associated = page.evaluate(
        "() => Array.from(document.querySelectorAll('label[for]')).every(label => "
        "document.getElementById(label.htmlFor) !== null)"
    )
    assert labels_are_associated, path
    unlabeled_controls = page.evaluate("""() => Array.from(document.querySelectorAll(
        'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]), select, textarea'
    )).filter((el) => {
        const hasLabel = el.labels && el.labels.length > 0;
        const hasAriaName = Boolean(el.getAttribute('aria-label') || el.getAttribute('aria-labelledby'));
        return !hasLabel && !hasAriaName;
    }).map((el) => ({tag: el.tagName, type: el.type || '', name: el.name || '', id: el.id || ''}))""")
    assert not unlabeled_controls, (path, "form controls without accessible names", unlabeled_controls)

    unnamed_actions = page.evaluate("""() => {
      const visible = (el) => {
        const style = getComputedStyle(el);
        const collapsed = Array.from(document.querySelectorAll('details:not([open])'))
          .some(details => details.contains(el) && !details.querySelector(':scope > summary')?.contains(el));
        return !collapsed && style.display !== "none" && style.visibility !== "hidden"
          && el.getClientRects().length > 0;
      };
      const accessibleName = (el) => {
        const labelledBy = el.getAttribute("aria-labelledby");
        const referenced = labelledBy
          ? labelledBy.split(/\\s+/).map((id) => document.getElementById(id))
              .filter(Boolean).map((node) => node.innerText || node.textContent).join(" ")
          : "";
        const imageAlt = Array.from(el.querySelectorAll("img[alt]"))
          .map((image) => image.getAttribute("alt")).join(" ");
        return (el.getAttribute("aria-label") || referenced || el.innerText
          || el.getAttribute("title") || imageAlt || "").trim();
      };
      return Array.from(document.querySelectorAll(
        "a[href], button, [role=button], [role=link]"
      )).filter((el) => visible(el) && !accessibleName(el))
        .map((el) => ({tag: el.tagName, role: el.getAttribute("role"),
          href: el.getAttribute("href"), className: el.className}));
    }""")
    assert not unnamed_actions, (path, "interactive elements without accessible names", unnamed_actions)

    images_without_alt = page.evaluate("""() => Array.from(document.querySelectorAll("img"))
      .filter((image) => image.getClientRects().length > 0 && !image.hasAttribute("alt"))
      .map((image) => image.getAttribute("src") || "inline image")""")
    assert not images_without_alt, (path, "images without alt attributes", images_without_alt)

    accessibility_references = page.evaluate("""() => {
      const ids = Array.from(document.querySelectorAll("[id]")).map((el) => el.id);
      const counts = ids.reduce((result, id) => {
        result[id] = (result[id] || 0) + 1;
        return result;
      }, {});
      const duplicateIds = Object.entries(counts)
        .filter(([, count]) => count > 1)
        .map(([id, count]) => ({id, count}));
      const brokenReferences = [];
      for (const attribute of ["aria-labelledby", "aria-describedby"]) {
        for (const element of document.querySelectorAll("[" + attribute + "]")) {
          for (const id of element.getAttribute(attribute).trim().split(/\\s+/).filter(Boolean)) {
            if (!document.getElementById(id)) {
              brokenReferences.push({attribute, id, tag: element.tagName});
            }
          }
        }
      }
      return {duplicateIds, brokenReferences};
    }""")
    assert not accessibility_references["duplicateIds"], (
        path, "document contains duplicate element IDs", accessibility_references
    )
    assert not accessibility_references["brokenReferences"], (
        path, "ARIA label/description references a missing element", accessibility_references
    )

    # Start keyboard navigation from the document, not from an autofocus
    # search field. Otherwise Tab advances from a page-specific initial focus
    # and makes this shared accessibility check depend on the previous route.
    page.bring_to_front()
    page.evaluate(
        "() => { document.body.setAttribute('tabindex', '-1'); document.body.focus(); }"
    )
    assert page.evaluate("() => document.activeElement === document.body"), (
        path, "could not establish document-level keyboard focus"
    )
    page.keyboard.press("Tab")
    keyboard_focus_diagnostics = page.evaluate(
        "() => { const el = document.activeElement; if (!el) return {activeElement: null}; "
        "const style = getComputedStyle(el); "
        "return {tag: el.tagName, id: el.id, className: el.className, "
        "href: el.getAttribute('href'), tabIndex: el.tabIndex, "
        "focusVisible: el.matches(':focus-visible'), outlineStyle: style.outlineStyle, "
        "outlineWidth: style.outlineWidth, outlineColor: style.outlineColor, "
        "visibility: style.visibility, display: style.display, "
        "transform: style.transform, rect: (() => { const r = el.getBoundingClientRect(); "
        "return {x:r.x,y:r.y,width:r.width,height:r.height}; })()}; }"
    )
    keyboard_focus_is_visible = (
        keyboard_focus_diagnostics.get("tag") in {"A", "BUTTON", "INPUT", "SELECT", "TEXTAREA"}
        or keyboard_focus_diagnostics.get("tabIndex", -1) >= 0
    ) and keyboard_focus_diagnostics.get("focusVisible") and (
        keyboard_focus_diagnostics.get("outlineStyle") != "none"
        and float(keyboard_focus_diagnostics.get("outlineWidth", "0px").replace("px", "")) >= 2
    )
    assert keyboard_focus_is_visible, (
        path, "first keyboard focus target has no visible focus indicator",
        keyboard_focus_diagnostics,
    )


def _assert_mobile_tables_are_scrollable_and_keyboard_reachable(page, path):
    page.set_viewport_size({"width": 320, "height": 900})
    tables = page.locator("table")
    for index in range(tables.count()):
        table = tables.nth(index)
        wrapper = table.locator("xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), ' table-wrap ')][1]")
        assert wrapper.count() == 1, (path, "table has no dedicated scroll region")
        assert wrapper.get_attribute("role") == "region", path
        assert wrapper.get_attribute("tabindex") == "0", path
        overflow = wrapper.evaluate("(el) => getComputedStyle(el).overflowX")
        assert overflow in ("auto", "scroll"), (path, overflow)

        dimensions = wrapper.evaluate("(el) => ({client: el.clientWidth, scroll: el.scrollWidth})")
        if dimensions["scroll"] <= dimensions["client"]:
            continue

        wrapper.evaluate("(el) => { el.scrollLeft = 0; el.focus(); }")
        assert wrapper.evaluate("(el) => document.activeElement === el"), path
        page.keyboard.press("End")
        assert wrapper.evaluate("(el) => el.scrollLeft > 0"), (path, "End did not scroll table to the right")
        page.keyboard.press("Home")
        assert wrapper.evaluate("(el) => el.scrollLeft === 0"), (path, "Home did not return table to the left")
        page.keyboard.press("ArrowRight")
        assert wrapper.evaluate("(el) => el.scrollLeft > 0"), (path, "ArrowRight did not scroll table")
        page.keyboard.press("ArrowLeft")
        assert wrapper.evaluate("(el) => el.scrollLeft === 0"), (path, "ArrowLeft did not scroll table back")

        # Arrow keys inside an editor must retain their native caret/navigation behavior.
        wrapper.evaluate("""(el) => {
          const input = document.createElement("input");
          input.type = "text";
          input.value = "keyboard";
          input.setAttribute("aria-label", "Temporary keyboard interaction check");
          input.style.position = "absolute";
          el.appendChild(input);
          input.focus();
          el.scrollLeft = 0;
        }""")
        page.keyboard.press("ArrowRight")
        assert wrapper.evaluate("(el) => el.scrollLeft === 0"), (path, "form control key was intercepted")
        wrapper.locator("input[aria-label='Temporary keyboard interaction check']").evaluate("(el) => el.remove()")


def _assert_admin_filters_and_forms(page, path):
    expected = {
        "/admin/users": ("#new-username", "#new-full-name", "#new-password", "#new-role"),
        "/admin/branches": ("#branch-code", "#branch-name"),
        "/admin/couriers": ("#courier-full-name",),
        "/admin/sections": ("#shelf-section-name", "#shelf-name"),
    }
    if path == "/admin/audit":
        assert page.get_by_role("heading", name="Аудит безопасности", exact=True).is_visible()
        assert page.locator("main table thead th").all_inner_texts() == ["Дата и время", "Событие", "Инициатор", "Объект", "Результат"]
        assert page.locator("main form").count() == 0
        return
    if path not in expected:
        return
    if path == "/admin/users":
        page.get_by_role("link", name="Добавить сотрудника").click()
    if path == "/admin/branches":
        page.locator("#admin-unit-query").fill("no-match-unit-xyz")
        assert page.get_by_text("Ничего не найдено", exact=True).is_visible()
        page.locator("#admin-unit-query").fill("")
        assert page.locator("#branch-code").count() == 0
        page.get_by_role("link", name="Добавить подразделение").click()
    if path == "/admin/couriers":
        page.locator("#admin-courier-query").fill("no-match-courier-xyz")
        assert page.get_by_text("Ничего не найдено", exact=True).is_visible()
        page.locator("#admin-courier-query").fill("")
        assert page.locator("#courier-full-name").count() == 0
        page.get_by_role("link", name="Добавить курьера", exact=True).click()
    if path == "/admin/sections":
        page.locator("#admin-storage-query").fill("no-match-storage-xyz")
        assert page.get_by_text("Ничего не найдено", exact=True).is_visible()
        page.locator("#admin-storage-query").fill("")
        page.get_by_role("link", name="Создать полку", exact=True).click()
    for selector in expected[path]:
        assert page.locator(selector).count() == 1, (path, selector)
        assert page.locator(selector).is_visible(), (path, selector)
    if path == "/admin/branches":
        assert page.locator("#branch-type").is_visible()
    if path == "/admin/couriers":
        assert page.locator("#courier-phone").count() == 0
    form = page.locator("form").filter(has=page.locator(expected[path][0]))
    assert form.count() == 1, (path, "expected form is missing")
    assert form.locator("button[type=submit]").count() >= 1, path
    if path == "/admin/sections":
        page.get_by_role("link", name="← К списку").click()
        if page.get_by_role("link", name="Секции", exact=True).count():
            page.get_by_role("link", name="Секции", exact=True).click()
            page.get_by_role("link", name="Создать секцию", exact=True).click()
            assert page.locator("#archive-section-name").is_visible()
            page.get_by_role("link", name="← К списку").click()
            page.get_by_role("link", name="Полки", exact=True).click()
    if path == "/admin/couriers":
        page.get_by_role("link", name="← К списку").click()
        assert page.locator("#admin-courier-status").is_visible()
    if path == "/admin/branches":
        page.get_by_role("link", name="← К списку").click()
        assert page.locator("#admin-unit-status").is_visible()
    if path == "/admin/users":
        page.get_by_role("link", name="← К списку").click()
        page.locator("#admin-user-query").fill("no-match-user-xyz")
        assert page.get_by_text("Ничего не найдено", exact=True).is_visible()
        page.locator("#admin-user-query").fill("")
        assert page.locator("[data-admin-user]").first.is_visible()


def _assert_status_contrast(page, path):
    classes = [
        "badge-in_branch", "badge-in_box", "badge-ready",
        "badge-in_transit", "badge-in_progress",
        "badge-in_archive", "badge-placed", "badge-completed",
        "badge-pending_return", "badge-lost", "badge-new", "badge-received",
        "badge-cancelled", "badge-not_found", "badge-packing", "badge-neutral",
        "badge-success", "badge-warning", "badge-info",
        "status-pill-success", "status-pill-muted", "status-pill-warning",
    ]
    results = page.evaluate("""(classes) => {
      const luminance = (value) => {
        const channels = value.match(/[\\d.]+/g).slice(0, 3).map(Number).map((v) => {
          v /= 255;
          return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
      };
      return classes.map((name) => {
        const node = document.createElement("span");
        node.className = name;
        node.textContent = "Статус";
        node.style.cssText = "position:fixed;left:-10000px;top:0";
        document.body.appendChild(node);
        const style = getComputedStyle(node);
        const foreground = style.color;
        const background = style.backgroundColor;
        const values = [luminance(foreground), luminance(background)].sort((a,b) => b-a);
        const ratio = (values[0] + 0.05) / (values[1] + 0.05);
        node.remove();
        return {name, foreground, background, ratio};
      });
    }""", classes)
    failures = [item for item in results if item["ratio"] < 4.5]
    assert not failures, (path, failures)


def test_postgresql_role_workspaces_render_responsively_in_chromium(
    postgres_browser_server, postgres_chromium
):
    base_url, suffix, target = postgres_browser_server
    workspaces = {
        "browser-branch": (
            "/dashboard", "/search", "/history", "/shipments",
            "/packing", "/transfer", "/branch/receive",
        ),
        "browser-archive": (
            "/dashboard", "/search", "/history", "/shipments",
            "/receive", "/placement", "/requests",
        ),
        "browser-central": (
            "/dashboard", "/search", "/history", "/shipments",
            "/central/packing", "/central/transfer",
            "/requests/new", "/central/custody",
        ),
        "browser-admin": (
            "/dashboard", "/search", "/history", "/admin", "/admin/users", "/admin/branches", "/admin/couriers",
            "/admin/sections", "/admin/incidents", "/admin/audit",
        ),
        "browser-viewer": ("/dashboard", "/search", "/history"),
    }
    if target:
        workspaces.pop("browser-viewer")
        workspaces["browser-branch"] += ("/requests/grouped",)
        workspaces["browser-archive"] = tuple(
            path for path in workspaces["browser-archive"] if path != "/requests"
        ) + ("/requests/archive/grouped", "/writeoff", "/storage")
        workspaces["browser-central"] = tuple(
            path for path in workspaces["browser-central"] if path != "/requests/new"
        ) + ("/requests/grouped", "/central/receive/grouped", "/writeoff")
        workspaces["browser-admin"] += ("/analytics",)
    for username, paths in workspaces.items():
        context = postgres_chromium.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        _login(page, base_url, f"{username}-{suffix}")
        for path in paths:
            _assert_page_responsive_and_labeled(page, base_url, path)
            if path.startswith("/admin/"):
                _assert_mobile_tables_are_scrollable_and_keyboard_reachable(page, path)
                _assert_admin_filters_and_forms(page, path)
            _assert_status_contrast(page, path)
        assert not page_errors, page_errors
        context.close()

def test_target_qr_keyboard_registration_and_packing(postgres_browser_server, postgres_chromium, tmp_path):
    base_url, suffix, target = postgres_browser_server
    if not target:
        pytest.skip("Target QR acceptance runs on the active schema")
    context = postgres_chromium.new_context()
    try:
        page = context.new_page()
        _login(page, base_url, f"browser-branch-{suffix}")
        page.wait_for_url("**/packing")
        assert page.locator(".sidebar nav a").all_inner_texts() == ["Коробки", "Поиск карт", "Отправления", "Заявки в архив", "Приёмка"]
        assert page.get_by_role("link", name="Зарегистрировать карту отдельно").count() == 0
        assert page.request.get(f"{base_url}/cards/register").status == 404
        number = "QR-" + uuid.uuid4().hex
        payload = json.dumps(dict(version=1, card_number=number,
                                  full_name=f"Synthetic QR patient {suffix}", birth_date="1980-01-01"))
        def scan(value):
            field = page.locator("#qr_payload")
            assert field.evaluate("(el) => document.activeElement === el")
            page.keyboard.insert_text(value)
            # Arm the navigation listener before submitting, including same-URL reloads.
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.keyboard.press("Enter")
        page.goto(f"{base_url}/packing")
        page.locator('input[name="service_year"]').fill("2024")
        page.get_by_role("button", name="Создать коробку").click()
        page.locator("#qr_payload").wait_for()
        assert page.locator("input#qr_payload").count() == 1
        assert not page.locator("#packing-query").is_visible()
        assert not page.locator("#manual-name").is_visible()
        page.get_by_role("button", name="Найти карту по ФИО").click()
        assert page.locator("#packing-query").is_visible()
        page.get_by_role("button", name="Создать карту вручную").click()
        assert page.locator("#manual-name").is_visible()
        assert not page.locator("#packing-query").is_visible()
        page.get_by_role("button", name="Найти карту по ФИО").click()
        assert page.locator("#packing-query").is_visible()
        assert not page.locator("#manual-name").is_visible()
        page.get_by_role("button", name="Создать карту вручную").click()
        page.locator("#manual-number").fill("temporary")
        page.locator("#manual-name").fill("Тестовый ввод")
        for _ in range(4):
            page.keyboard.press("Shift+Tab")
        assert page.locator("#qr_payload:focus").count() == 1
        assert page.locator("#manual-name").is_visible()
        assert page.locator("#manual-number").input_value() == "temporary"
        page.locator("#manual-name").press("Escape")
        assert not page.locator("#manual-name").is_visible()
        assert page.locator("[data-branch-toggle=manual-panel]:focus").count() == 1
        page.keyboard.press("Enter")
        assert page.locator("#manual-name").input_value() == "Тестовый ввод"
        page.locator("#qr_payload").focus()
        scan(payload)
        page.locator(".flash-success").wait_for()
        assert page.locator("#manual-number").input_value() == ""
        assert page.locator("#manual-name").input_value() == ""
        assert not page.locator("#manual-name").is_visible()
        assert "Карта зарегистрирована" in page.locator(".flash-success").inner_text()
        assert page.locator(".operation-card-number").count() == 1
        scan(payload)
        page.locator(".flash-success").wait_for()
        assert "уже находится" in page.locator(".flash-success").inner_text()
        assert page.locator(".operation-card-number").count() == 1
        scan("invalid QR")
        page.locator(".flash-error").wait_for()
        assert page.locator(".operation-card-number").count() == 1
        page.get_by_role("link", name="Ко всем коробкам", exact=False).click()
        page.get_by_role("link", name="Открыть коробку", exact=False).click()
        assert page.locator(".operation-card-number").count() == 1
        artifact_dir = Path(os.environ.get("MEDARCHIVE_UI_ARTIFACTS", tmp_path))
        artifact_dir.mkdir(parents=True, exist_ok=True)
        assert page.get_by_role("link", name="Печать маркировки").count() == 1
        assert page.get_by_role("link", name="Печать реестра").count() == 1
        page.screenshot(path=artifact_dir / "branch-packed-application.png", full_page=True)
        reference = context.new_page()
        prototype = Path(__file__).resolve().parents[1] / (
            "docs/ux-audit/prototypes/UX-08-01-BRANCH-APPROVED-V8.html"
        )
        reference.set_content(prototype.read_text(encoding="utf-8"))
        reference.locator("#create-box").click()
        reference.locator("#demo-qr").click()
        reference.screenshot(path=artifact_dir / "branch-packed-reference.png", full_page=True)
        reference.close()
        page.goto(f"{base_url}/packing")
        page.locator('input[name="service_year"]').fill("2024")
        page.get_by_role("button", name="Создать коробку").click()
        another_payload = json.dumps(dict(version=1, card_number="QR-" + uuid.uuid4().hex,
                                          full_name=f"Second synthetic patient {suffix}", birth_date="1980-01-01"))
        scan(another_payload)
        page.locator(".flash-success").wait_for()

        page.locator(".sidebar nav").get_by_role("link", name="Отправления", exact=True).click()
        assert page.get_by_role("heading", name="Реестр отправлений").is_visible()
        assert page.get_by_role("heading", name="Черновики").is_visible()
        assert page.get_by_role("heading", name="Распределение коробок").is_visible()
        assert page.get_by_label("Создано с").count() == 1
        filters = page.locator("#sent-register .shipment-filter")
        assert filters.locator('label:has(input[type="date"])').evaluate_all(
            "(labels) => labels.every(label => ['flex', 'inline-flex'].includes(getComputedStyle(label).display) && getComputedStyle(label).alignItems === 'center')"
        )
        assert filters.locator('input[type="date"]').evaluate_all(
            "(inputs) => inputs.every(input => Math.abs(input.getBoundingClientRect().height - 40) <= 1)"
        )

        # Create a synthetic courier through the actual administration form.
        with postgres_chromium.new_context() as admin:
            admin_page = admin.new_page()
            _login(admin_page, base_url, f"browser-admin-{suffix}")
            admin_page.locator(".sidebar nav").get_by_role("link", name="Курьеры").click()
            courier_name = f"Синтетический курьер {suffix}"
            second_courier = f"Второй курьер {suffix}"
            for name in (courier_name, second_courier):
                admin_page.get_by_role("link", name="Добавить курьера", exact=True).click()
                admin_page.locator("#courier-full-name").fill(name)
                admin_page.locator('form[action="/admin/couriers"] button[type=submit]').click()
                admin_page.wait_for_url("**/admin/couriers?selected=*")
                assert admin_page.locator("#courier-full-name").input_value() == name
                admin_page.get_by_role("link", name="← К списку").click()
                admin_page.get_by_text(name, exact=True).first.wait_for()
            courier_row = admin_page.get_by_role("row").filter(has_text=courier_name)
            courier_row.get_by_role("link", name="Открыть", exact=True).click()
            assert admin_page.get_by_role("heading", name="Курьеры", exact=True).is_visible()
            assert admin_page.locator("#courier-full-name").input_value() == courier_name
            admin_page.screenshot(path=artifact_dir / "admin-courier-application.png", full_page=True)

        # The courier directory was changed in another browser session.
        page.reload()
        draft = page.locator('form[action="/transfer/drafts"]')
        assignments = draft.locator('select[name="box_courier"]')
        assert assignments.count() == 2
        draft.locator("#batch-courier").select_option(label=courier_name)
        assign = draft.get_by_role("button", name="Назначить курьера", exact=True)
        assert assign.is_disabled()
        count = draft.locator("[data-choice-count]")
        assert count.inner_text() == "Выбрано: 0 · Назначено: 0"
        draft.get_by_role("checkbox").nth(0).check()
        draft.get_by_role("checkbox").nth(1).check()
        assert count.inner_text() == "Выбрано: 2 · Назначено: 0"
        draft.get_by_role("checkbox").nth(1).uncheck()
        assert count.inner_text() == "Выбрано: 1 · Назначено: 0"
        draft.locator("[data-clear-choice]").click()
        assert count.inner_text() == "Выбрано: 0 · Назначено: 0" and assign.is_disabled()
        for index, name in enumerate((second_courier, courier_name)):
            draft.get_by_role("checkbox").nth(index).check()
            draft.locator("#batch-courier").select_option(label=name)
            draft.get_by_role("button", name="Назначить курьера", exact=True).click()
            assert draft.locator("[data-assignment-summary]").get_by_text(name, exact=False).is_visible()
            assert count.inner_text() == f"Выбрано: 0 · Назначено: {index + 1}"
        page.screenshot(path=artifact_dir / "branch-assignment-application.png", full_page=True)
        draft.get_by_role("button", name="Создать черновики").click()
        page.get_by_role("heading", name="Черновики").wait_for()
        page.screenshot(path=artifact_dir / "branch-shipment-draft-application.png", full_page=True)
        drafts = page.locator(".branch-draft-card").filter(
            has=page.get_by_role("button", name="Передать курьеру")
        )
        assert drafts.count() == 2
        cancel = drafts.first.get_by_role("button", name="Отменить черновик")
        cancel.click()
        page.locator("dialog[open]").get_by_role("button", name="Отмена").click()
        assert cancel.evaluate("b => document.activeElement === b")
        assert drafts.count() == 2
        reserved = context.new_page()
        try:
            reserved.goto(f"{base_url}/packing")
            locked_row = reserved.locator(".branch-boxrow").filter(has_text="В черновике").first
            assert locked_row.get_by_role("button", name="Списать").is_disabled()
            locked_row.get_by_role("link", name="Открыть коробку", exact=False).click()
            assert reserved.get_by_text("Состав доступен только для просмотра.", exact=False).is_visible()
            assert reserved.locator(".operation-card-number").count() == 1
            assert reserved.locator("#qr_payload").count() == 0
            assert reserved.get_by_role("button", name="Убрать из коробки").is_disabled()
        finally:
            reserved.close()
        drafts.filter(has=page.get_by_text(f"Курьер: {courier_name}", exact=True)).get_by_role("button", name="Передать курьеру").click()
        page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
        page.locator(".flash-success").wait_for()

        assert drafts.count() == 1
        drafts.filter(has=page.get_by_text(f"Курьер: {second_courier}", exact=True)).get_by_role("button", name="Передать курьеру").click()
        page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
        page.locator(".flash-success").wait_for()

        register = page.locator("#sent-register")
        assert register.locator("table.shipment-table tbody tr").count() == 2
        shipment_number = register.locator("table.shipment-table tbody tr").filter(has_text=courier_name).first.locator("td").first.inner_text().strip()
        assert register.get_by_role("columnheader").all_inner_texts() == ["Отправление", "Маршрут", "Курьер", "Состав", "Статус", "Создано"]
        register.get_by_role("link", name="Завершённые").click()
        assert register.locator("table.shipment-table tbody tr").count() == 0
        register.get_by_role("link", name="Текущие").click()
        assert register.locator("table.shipment-table tbody tr").count() == 2

        with postgres_chromium.new_context() as archive:
            archive_page = archive.new_page()
            _login(archive_page, base_url, f"browser-archive-{suffix}")
            archive_page.locator(".sidebar nav").get_by_role("link", name="Приёмка").click()
            shipment = archive_page.locator(".receipt-shipment").filter(has_text=courier_name)
            shipment.get_by_role("link", name="Открыть отправление").click()
            assert "Хронология" not in archive_page.content()
            assert archive_page.locator('a[href^="/history/"]').count() == 0
            assert archive_page.get_by_role("link", name="Состав и исправление приёмки").is_visible()
            archive_page.screenshot(path=artifact_dir / "archive-receipt-application.png", full_page=True)
            archive_page.locator('form[action="/receive/discrepancy"] button[aria-label^="Не поступила"]').click()
            archive_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
            assert archive_page.get_by_role("button", name="Снять отметку").is_visible()
            assert archive_page.locator('form[action="/receive/box"]').count() == 0
            archive_page.get_by_role("button", name="Снять отметку").click()
            archive_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
            assert archive_page.locator('form[action="/receive/box"]').count() == 1
            archive_page.get_by_label("Фактическое количество").fill("1")
            archive_page.locator('form[action="/receive/box"] button').click()
            archive_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
            archive_page.locator(".flash-success").wait_for()
            archive_page.get_by_role("article").get_by_role("link", name="К размещению").click()
            assert archive_page.get_by_role("heading", name="Коробка", exact=False).is_visible()
            archive_page.get_by_role("button", name="Разместить", exact=True).click()
            assert archive_page.locator("#place-dialog").is_visible()
            archive_page.locator("#place-dialog").get_by_role("button", name="Отмена").click()
            assert archive_page.get_by_role("button", name="Переложить карты").count() == 0
            assert archive_page.locator("#repack-dialog select").input_value() == ""
            assert archive_page.locator("#repack-dialog").is_visible()
            card_row = archive_page.locator("#repack-dialog .repack-card").first
            geometry = card_row.evaluate("""el => {
                const row = el.getBoundingClientRect();
                const check = el.querySelector('input').getBoundingClientRect();
                const text = el.querySelector('span').getBoundingClientRect();
                return {left: check.left-row.left, width: check.width,
                        gap: text.left-check.right, overflow: text.right-row.right};
            }""")
            assert abs(geometry["left"]) <= 2, geometry
            assert 17 <= geometry["width"] <= 19, geometry
            assert 10 <= geometry["gap"] <= 18, geometry
            assert geometry["overflow"] <= 2, geometry
            archive_page.locator("#repack-dialog").get_by_role("button", name="Подтвердить перенос", exact=True).click()
            assert "Выберите хотя бы одну карту" in archive_page.locator("#repack-dialog [role=alert]").inner_text()
            assert archive_page.locator("#repack-dialog input:focus").count() == 1
            card_row.locator("input").check()
            archive_page.locator("#repack-dialog").get_by_role("button", name="Отмена").click()
            assert not card_row.locator("input").is_checked()
            archive_page.screenshot(path=artifact_dir / "archive-storage-application.png", full_page=True)
            archive_page.locator(".sidebar nav").get_by_role("link", name="Загрузка архива").click()
            archive_page.get_by_role("link", name="Таблица", exact=True).click()
            search = archive_page.get_by_placeholder("Коробка, карта или ФИО")
            search.fill(number)
            archive_page.locator("#archive-report-results").get_by_role("link", name="Открыть", exact=True).wait_for()
            assert number not in archive_page.url and "number=" not in archive_page.url
            assert search.input_value() == number
            assert archive_page.locator("#archive-report-results tbody tr").count() == 1
            search.fill("no-match-" + suffix)
            archive_page.locator("#archive-report-results").get_by_text("По заданным фильтрам коробок нет").wait_for()
            assert search.evaluate("(el) => document.activeElement === el")
            search.fill(number)
            archive_page.locator("#archive-report-results").get_by_role("link", name="Открыть", exact=True).wait_for()
            archive_page.screenshot(path=artifact_dir / "archive-occupancy-application.png", full_page=True)

        with postgres_chromium.new_context() as central:
            central_page = central.new_page()
            _login(central_page, base_url, f"browser-central-{suffix}")
            central_page.locator(".sidebar nav").get_by_role("link", name="Заявки в архив").click()
            central_page.get_by_role("button", name="Создать заявку", exact=True).click()
            central_page.get_by_role("button", name="Найти карту по ФИО").click()
            query = central_page.get_by_placeholder("Введите фамилию")
            query.fill(f"Synthetic QR patient {suffix}")
            central_page.get_by_role("button", name="Добавить в заявку").click()
            central_page.locator("#draft-feedback .flash-success").wait_for()
            assert query.input_value() == f"Synthetic QR patient {suffix}" and query.is_visible()
            central_page.locator("#co-matches").get_by_text("Подходящих карт нет.", exact=True).wait_for()
            assert central_page.locator("#draft-composition").get_by_role("button", name="Убрать").count() == 1
            central_page.get_by_role("button", name="Убрать", exact=True).click()
            central_page.locator("#co-matches").get_by_role("button", name="Добавить в заявку").wait_for()
            assert query.input_value() == f"Synthetic QR patient {suffix}"
            central_page.get_by_role("button", name="Добавить в заявку").click()
            central_page.locator("#draft-composition").get_by_role("button", name="Убрать").wait_for()
            central_page.locator("#co-matches").get_by_text("Подходящих карт нет.", exact=True).wait_for()
            assert query.is_visible()
            central_page.screenshot(path=artifact_dir / "p07-f14-preserved-search.png", full_page=True)
            central_page.get_by_role("button", name="Отправить заявку в архив").wait_for()
            central_page.screenshot(path=artifact_dir / "central-request-draft-application.png", full_page=True)
            request_id = parse_qs(urlsplit(central_page.url).query)["selected_request"][0]
            request_number = central_page.locator("main h1").inner_text().removeprefix("Заявка ")
            assert request_number.startswith("P09-") and request_number[4:].isdigit()
            central_page.get_by_role("button", name="Отправить заявку в архив").click()
            central_page.locator("dialog[open]").get_by_role("button", name="Отмена", exact=True).click()
            central_page.get_by_role("button", name="Отправить заявку в архив").click()
            central_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
            central_page.locator(".co-tag").filter(has_text="Отправлена в архив").wait_for()

            with postgres_chromium.new_context() as archive:
                archive_page = archive.new_page()
                _login(archive_page, base_url, f"browser-archive-{suffix}")
                archive_page.locator(".sidebar nav").get_by_role("link", name="Заявки").click()
                archive_page.locator(f'a[href$="selected_request={request_id}"]').click()
                assert archive_page.locator("#archive-request-print").count() == 0
                archive_page.evaluate("window.print = () => {}")
                archive_page.get_by_role("button", name="Распечатать реестр карт").click()
                assert not archive_page.locator("#archive-request-print").is_visible()
                archive_page.emulate_media(media="print")
                assert archive_page.locator("#archive-request-print").is_visible()
                archive_page.emulate_media(media="screen")
                archive_page.evaluate("window.dispatchEvent(new Event('afterprint'))")
                archive_page.get_by_role("button", name="Начать обработку", exact=True).click()
                archive_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
                assert archive_page.locator(".issue-table tbody tr").count() == 1
                assert not archive_page.locator("#prepare-issue").count()
                archive_page.locator("input[form=found]").check()
                archive_page.click("#found button[type=submit]")
                archive_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
                fulfillment = archive_page.locator('form[action="/requests/archive/grouped/draft"]')
                assert not fulfillment.locator('select[name^="issue_"]').count()
                fulfillment.get_by_role("combobox", name="Курьер").select_option(label=courier_name)
                fulfillment.get_by_role("button", name="Подготовить единое отправление").click()
                archive_page.get_by_role("link", name="Печать реестра", exact=True).wait_for()
                archive_page.screenshot(path=artifact_dir / "p05-archive-issue.png", full_page=True)
                archive_page.get_by_role("link", name="Состав отправления").click()
                archive_page.get_by_role("link", name="Изменить курьера").click()
                change_courier = archive_page.locator("#change-courier")
                change_courier.get_by_role("combobox", name="Курьер").select_option(label=second_courier)
                change_courier.get_by_role("button", name="Сохранить курьера").click()
                archive_page.locator(".flash-success").wait_for()
                assert archive_page.locator("#change-courier select").input_value() == archive_page.locator("#change-courier option").filter(has_text=second_courier).get_attribute("value")
                archive_page.screenshot(path=artifact_dir / "p07-f26-courier-changed.png", full_page=True)
                handover = archive_page.get_by_role("button", name="Передать все карты курьеру")
                posts = []
                archive_page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
                handover.click()
                dialog = archive_page.locator("dialog[open]")
                assert dialog.locator("button:focus").inner_text() == "Отмена"
                archive_page.keyboard.press("Escape")
                archive_page.wait_for_selector('form[action$="/handover"] button:focus')
                assert not posts
                handover.click()
                dialog.get_by_role("button", name="Подтвердить", exact=True).click()
                archive_page.locator(".flash-success").wait_for()
                assert posts == [base_url + "/requests/archive/grouped/handover"]

            central_page.locator(".sidebar nav").get_by_role("link", name="Получение карт").click()
            central_page.get_by_role("row").filter(has=central_page.get_by_role("cell", name=request_number, exact=True)).get_by_role(
                "link", name="Открыть отправление", exact=True
            ).click()
            central_page.get_by_label("Фактическое количество").fill("1")
            central_page.locator('[name=composition_mismatch]').select_option("false")
            assert central_page.get_by_text(f"Ответственность: Курьер — {second_courier}", exact=False).is_visible()
            central_page.screenshot(path=artifact_dir / "p05-central-receipt.png", full_page=True)
            central_page.locator('form[action="/receive/issue"] button').click()
            central_page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
            central_page.get_by_text("Ответственность: ЦО", exact=True).wait_for()
            central_page.locator("article tbody").get_by_text(number, exact=False).wait_for()
            assert central_page.get_by_role("link", name="Внешнее хранение", exact=True).count()
            central_page.locator(".sidebar nav").get_by_role("link", name="Карты ЦО").click()
            central_page.get_by_role("button", name="Найти карту по ФИО").click()
            central_page.get_by_placeholder("Введите фамилию").fill("no-match-"+suffix)
            assert central_page.get_by_text("Подходящих карт нет.").is_visible()
            central_page.get_by_placeholder("Введите фамилию").fill(f"Synthetic QR patient {suffix}")
            central_page.get_by_role("link", name=number, exact=True).wait_for()
            central_page.locator(".sidebar nav").get_by_role("link", name="Отправка коробок").click()
            central_page.get_by_role("button", name="Создать коробку", exact=True).click()
            central_page.get_by_role("heading", name="Наполнение коробки").wait_for()
            scanner = central_page.get_by_label("Сканируйте QR медицинской карты")
            scanner.fill(payload)
            scanner.press("Enter")
            central_page.get_by_text(number, exact=True).wait_for()
            central_page.get_by_role("button", name="Убрать из коробки").click()
            central_page.get_by_text("Коробка пуста.", exact=True).wait_for()
            scanner.fill(payload)
            scanner.press("Enter")
            central_page.get_by_text(number, exact=True).wait_for()
            central_page.screenshot(path=artifact_dir / "central-packing-application.png", full_page=True)
            central_page.get_by_role("link", name="← Ко всем коробкам").click()
            dispatch = central_page.locator('form[action="/central/transfer/draft"]')
            dispatch.get_by_role("checkbox").first.check()
            dispatch.get_by_label("Курьер").select_option(label=courier_name)
            dispatch.get_by_role("button", name="Создать черновик отправления").click()
            central_page.get_by_role("button", name="Передать курьеру", exact=True).wait_for()
            assert central_page.get_by_role("button", name="Отменить черновик", exact=True).is_visible()
        with postgres_chromium.new_context(viewport={"width": 1440, "height": 900}) as admin:
            admin_page = admin.new_page()
            _login(admin_page, base_url, f"browser-admin-{suffix}")

            def open_object(registry, query, expected):
                admin_page.goto(base_url + "/search?registry=" + registry)
                admin_page.locator("#admin-object-query").fill(query)
                row = admin_page.locator("#admin-object-results tbody tr").filter(has=admin_page.get_by_role("cell", name=expected, exact=True))
                row.get_by_role("link", name="Открыть", exact=True).click()
                assert admin_page.get_by_role("heading", name="Карточка объекта").is_visible()
                assert admin_page.get_by_role("region", name="Реквизиты объекта").get_by_text(expected, exact=True).is_visible()
                assert admin_page.get_by_role("link", name="История", exact=True).is_visible()
                assert admin_page.locator(".history-row").count() == 0
                assert admin_page.locator("main form[method=post]").count() == 0
                admin_page.screenshot(path=artifact_dir / f"admin-v6-{registry}-detail-application.png", full_page=True)

            open_object("cards", f"Synthetic QR patient {suffix}", number)
            open_object("shipments", shipment_number, shipment_number)
            composition = admin_page.get_by_role("region", name="Состав")
            # The inner locator must be relative to each candidate row, not to the region.
            box_row = composition.get_by_role("row").filter(
                has=admin_page.get_by_role("cell", name="Коробка", exact=True)
            )
            assert box_row.count() == 1, composition.inner_text()
            box_number = box_row.get_by_role("cell").nth(1).inner_text()
            assert box_number.strip()
            assert composition.get_by_role("cell", name=number, exact=True).is_visible(), composition.inner_text()
            open_object("boxes", box_number, box_number)
            assert admin_page.locator("summary").filter(has_text="История циклов хранения").count() == 0
            assert "История состава" not in admin_page.content()
            admin_page.get_by_role("link", name="История", exact=True).click()
            assert admin_page.get_by_role("heading",name="История объекта").is_visible()
            for action in ("Карта добавлена в коробку", "Карта извлечена из коробки"):
                row = admin_page.locator(".history-row").filter(has_text=number).filter(has_text=action).first
                assert "2024" in row.inner_text() and "Browser Test Branch" in row.inner_text()
                assert row.locator("time").inner_text().strip()
                assert "не указан" not in row.locator(".history-by").inner_text()
            cycle_url = f"{base_url}/admin/objects/boxes/{uuid.uuid4()}/cycles/{uuid.uuid4()}"
            assert admin_page.goto(cycle_url).status == 404
            with postgres_chromium.new_context() as unauthorized:
                unauthorized_page = unauthorized.new_page()
                _login(unauthorized_page, base_url, f"browser-archive-{suffix}")
                assert unauthorized_page.goto(cycle_url).status == 403
            open_object("requests", request_number, request_number)
            # Removing and re-adding a card retains the removed historical item.
            request_rows = admin_page.get_by_role("region", name="Состав").get_by_role("row").filter(
                has=admin_page.get_by_role("cell", name=number, exact=True)
            )
            assert request_rows.count() == 2, request_rows.all_inner_texts()
            excluded = request_rows.filter(has_text="Исключена заявителем")
            assert excluded.count() == 1 and excluded.is_visible()
            current = request_rows.filter(has_not_text="Исключена заявителем")
            assert current.count() == 1 and current.is_visible()
            assert "2024" in current.inner_text()
    finally:
        context.close()


def test_approved_workspace_composition(postgres_browser_server, postgres_chromium, tmp_path):
    base_url, suffix, target = postgres_browser_server
    if not target:
        pytest.skip("The approved workspaces use the active PostgreSQL schema")
    prototypes = Path(__file__).resolve().parents[1] / "docs/ux-audit/prototypes"
    cases = (
        ("branch", "/packing", "01-BRANCH-APPROVED-V8", 1200, 215),
        ("central", "/dashboard", "02-CO-APPROVED-V11", 1320, 240),
        ("archive", "/dashboard", "03-ARCHIVE-APPROVED-V14", 1250, 205),
        ("admin", "/admin", "04-ADMIN-APPROVED-V6", 1320, 240),
        ("admin", "/analytics", "05-ANALYTICS-APPROVED-V5", 1320, 240),
    )
    artifact_dir = Path(os.environ.get("MEDARCHIVE_UI_ARTIFACTS", tmp_path))
    artifact_dir.mkdir(parents=True, exist_ok=True)
    for username, path, prototype, width, sidebar_width in cases:
        with postgres_chromium.new_context(viewport={"width": 1440, "height": 900}) as context:
            page = context.new_page()
            page.set_content((prototypes / f"UX-08-{prototype}.html").read_text(encoding="utf-8"))
            expected_header = page.locator("header").first.evaluate(
                "(node) => getComputedStyle(node).backgroundColor"
            )
            page.screenshot(path=artifact_dir / f"{prototype}-reference.png", full_page=True)
            _login(page, base_url, f"browser-{username}-{suffix}")
            response = page.goto(f"{base_url}{path}")
            assert response is not None and response.status == 200
            header = page.locator(".workspace-header")
            nav = page.locator(".sidebar")
            main = page.locator("main")
            assert header.evaluate("(node) => getComputedStyle(node).backgroundColor") == expected_header
            assert main.evaluate("(node) => getComputedStyle(node).borderRadius") == "13px"
            assert main.evaluate("(node) => getComputedStyle(node).fontFamily").startswith('"Segoe UI"')
            assert page.locator(".app-shell").bounding_box()["width"] == width
            nav_box, main_box = nav.bounding_box(), main.bounding_box()
            assert nav_box["width"] == sidebar_width
            assert nav_box["y"] == main_box["y"] > header.bounding_box()["height"]
            assert main_box["x"] - nav_box["x"] - nav_box["width"] == 18
            page.screenshot(path=artifact_dir / f"{prototype}-application.png", full_page=True)
            page.set_viewport_size({"width": 390, "height": 900})
            assert main.bounding_box()["y"] > nav.bounding_box()["y"]


def test_approved_workspace_navigation(postgres_browser_server, postgres_chromium, tmp_path):
    base_url, suffix, target = postgres_browser_server
    if not target:
        pytest.skip("The approved navigation uses the active PostgreSQL schema")
    cases = {
        "branch": ("/packing", ["Коробки", "Поиск карт", "Отправления", "Заявки в архив", "Приёмка"]),
        "central": ("/dashboard", ["Главная", "Карты ЦО", "Заявки в архив", "Получение карт",
                                    "Отправка коробок", "Отправления"]),
        "archive": ("/dashboard", ["Главная", "Приёмка", "Хранение", "Заявки",
                                    "Отправления", "Загрузка архива"]),
        "admin": ("/admin", ["Главная", "Пользователи", "Подразделения", "Курьеры",
                             "Структура архива", "Поиск объектов", "Аудит безопасности"]),
    }
    nested = {
        ("admin", "Поиск объектов"): "Восстановление карт",
    }
    artifact_dir = Path(os.environ.get("MEDARCHIVE_UI_ARTIFACTS", tmp_path))
    artifact_dir.mkdir(parents=True, exist_ok=True)
    prototype = Path(__file__).resolve().parents[1] / "docs/ux-audit/prototypes/UX-08-04-ADMIN-APPROVED-V6.html"
    with postgres_chromium.new_context(viewport={"width": 1440, "height": 900}) as context:
        reference = context.new_page()
        reference.set_content(prototype.read_text(encoding="utf-8"))
        for index, label in enumerate(cases["admin"][1], 1):
            reference.locator("#nav").get_by_role("button", name=label, exact=True).click()
            reference.screenshot(path=artifact_dir / f"admin-v6-{index}-reference.png", full_page=True)
        reference.locator("#nav").get_by_role("button", name="Пользователи", exact=True).click()
        reference.get_by_role("row").filter(has=reference.get_by_role("cell", name="petrov", exact=True)).get_by_role("button", name="Открыть", exact=True).click()
        for tab in ("Профиль", "Полномочия", "Безопасность", "История изменений"):
            reference.get_by_role("button", name=tab, exact=True).click()
            reference.screenshot(path=artifact_dir / f"admin-v6-user-{tab}-reference.png", full_page=True)
        reference.locator("#nav").get_by_role("button", name="Структура архива", exact=True).click()
        for label, key in (("Полки", "shelves"), ("Секции", "sections")):
            reference.get_by_role("button", name=label, exact=True).click()
            reference.screenshot(path=artifact_dir / f"admin-v6-{key}-populated-reference.png", full_page=True)
            reference.get_by_role("button", name="Открыть", exact=True).first.click()
            reference.screenshot(path=artifact_dir / f"admin-v6-{key}-detail-reference.png", full_page=True)
            reference.get_by_role("button", name="← К списку", exact=True).click()
        reference.locator("#nav").get_by_role("button", name="Поиск объектов", exact=True).click()
        for label, key in (("Карты", "cards"), ("Коробки", "boxes"), ("Отправления", "shipments"), ("Заявки", "requests")):
            reference.get_by_role("button", name=label, exact=True).click()
            reference.get_by_role("button", name="Открыть", exact=True).first.click()
            reference.screenshot(path=artifact_dir / f"admin-v6-{key}-detail-reference.png", full_page=True)
            reference.get_by_role("button", name="← К реестру", exact=True).click()
    for role, (start, expected) in cases.items():
        with postgres_chromium.new_context(viewport={"width": 1440, "height": 900}) as context:
            page = context.new_page()
            _login(page, base_url, f"browser-{role}-{suffix}")
            page.wait_for_url(base_url + start)
            nav = page.get_by_role("navigation", name="Разделы системы")
            assert nav.get_by_role("link").all_inner_texts() == expected
            for label in expected:
                nav.get_by_role("link", name=label, exact=True).click()
                assert page.locator("main h1").is_visible()
                assert nav.get_by_role("link").all_inner_texts() == expected
                if role == "admin" and label == "Поиск объектов":
                    for registry in ("Коробки", "Отправления", "Заявки", "Карты"):
                        page.get_by_role("link", name=registry, exact=True).click()
                        assert page.locator("#admin-object-query").is_visible()
                        page.locator("#admin-object-query").fill("no-match-object-xyz")
                        page.get_by_text("Ничего не найдено", exact=True).wait_for()
                    page.goto(base_url + "/search?query=no-match-object-xyz")
                    assert page.locator("#admin-object-query").input_value() == "no-match-object-xyz"
                    assert page.get_by_text("Ничего не найдено", exact=True).is_visible()
                    page.locator("#admin-object-query").fill("")
                    page.get_by_text("Поиск…", exact=True).wait_for(state="hidden")
                    page.screenshot(path=artifact_dir / "admin-v6-objects-application.png", full_page=True)
                if role == "admin":
                    for width in (320, 390, 768, 800, 801, 1024, 1440):
                        page.set_viewport_size({"width": width, "height": 900})
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (label, width)
                    page.screenshot(path=artifact_dir / f"admin-v6-{expected.index(label)+1}-application.png", full_page=True)
                if role == "central":
                    page.screenshot(path=artifact_dir / f"central-v11-{expected.index(label)+1}-application.png", full_page=True)
                if role == "archive":
                    if label != "Главная":
                        assert page.locator(".archive-v14").evaluate("(el) => getComputedStyle(el).fontSize") == "16px"
                        tabs = page.locator(".archive-v14-tabs")
                        if tabs.count():
                            assert tabs.evaluate("(el) => getComputedStyle(el).display") == "flex"
                            assert tabs.evaluate("(el) => parseFloat(getComputedStyle(el).gap)") == 8
                    if label == "Загрузка архива":
                        sections = page.locator(".report-section")
                        if sections.count():
                            button = sections.first.get_by_role("button", name="Открыть", exact=True)
                            button.click()
                            assert sections.first.get_by_role("button", name="Свернуть", exact=True).is_visible()
                            assert sections.first.locator(".report-section-body").is_visible()
                            button = sections.first.get_by_role("button", name="Свернуть", exact=True)
                            button.click()
                            assert not sections.first.locator(".report-section-body").is_visible()
                    assert page.get_by_role("link", name="Размещение и перегруппировка", exact=True).count() == 0
                    if label == "Хранение":
                        tabs = page.get_by_role("navigation", name="Хранение коробок")
                        assert tabs.get_by_role("link").all_inner_texts() == ["Без размещения", "На полках", "Все коробки"]
                        for tab in ("На полках", "Все коробки", "Без размещения"):
                            tabs.get_by_role("link", name=tab, exact=True).click()
                            assert page.get_by_role("heading", name="Хранение", exact=True).is_visible()
                    page.screenshot(path=artifact_dir / f"archive-v14-{expected.index(label)+1}-application.png", full_page=True)
                if role == "admin" and label == "Пользователи":
                    page.locator("#admin-user-query").fill(f"browser-archive-{suffix}")
                    page.locator(".admin-v6-table").get_by_role("link", name="Открыть", exact=True).click()
                    tabs = page.get_by_role("navigation", name="Вкладки карточки сотрудника")
                    assert tabs.get_by_role("link").all_inner_texts() == [
                        "Профиль", "Полномочия", "Безопасность", "История изменений"
                    ]
                    for tab in ("Полномочия", "Безопасность", "История изменений", "Профиль"):
                        tabs.get_by_role("link", name=tab, exact=True).click()
                        assert page.get_by_role("heading", name="Карточка сотрудника").is_visible()
                        if tab == "Полномочия":
                            assert page.get_by_text("Исправление данных карты:", exact=False).is_visible()
                            assert "card_correct" not in page.locator("main").inner_text()
                            extra = page.locator("details").filter(has=page.get_by_text("Дополнительные полномочия архива", exact=True))
                            assert extra.is_visible()
                            assert not extra.locator("form").first.is_visible()
                            extra.locator("summary").click()
                            assert extra.locator('form[action$="/permissions/card_writeoff_execute"]').is_visible()
                            assert extra.locator('form[action$="/permissions/placement_correct"]').is_visible()
                            extra.locator("summary").click()
                        if tab == "Безопасность":
                            assert page.get_by_role("button", name="Сбросить пароль", exact=True).is_visible()
                        for width in (320, 390, 768, 800, 801, 1024, 1440):
                            page.set_viewport_size({"width": width, "height": 900})
                            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (tab, width)
                        page.screenshot(path=artifact_dir / f"admin-v6-user-{tab}-application.png", full_page=True)
                    page.screenshot(path=artifact_dir / "admin-user-application.png", full_page=True)
                if action := nested.get((role, label)):
                    assert page.get_by_role("navigation", name="Работа с объектами").count() == 0
                    page.get_by_text("Дополнительные возможности", exact=True).click()
                    page.get_by_role("link", name=action, exact=True).click()
                    assert page.locator("main h1").is_visible()
                    assert nav.get_by_role("link").all_inner_texts() == expected
            if role == "admin":
                # Use a disposable employee, not a fixture used by other role scenarios.
                page.goto(base_url + "/admin/users")
                page.get_by_role("link", name="Добавить сотрудника").click()
                login = f"v6-employee-{suffix}"
                name = f"V6 employee {suffix}"
                page.locator("#new-username").fill(login)
                page.locator("#new-full-name").fill(name)
                page.locator("#new-password").fill(PASSWORD)
                page.locator("#new-role").select_option("archive")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.get_by_role("button", name="Создать", exact=True).click()
                page.locator("#admin-user-query").fill(login)
                page.locator(".admin-v6-table").get_by_role("link", name="Открыть", exact=True).click()
                employee_url = page.url.split("?")[0]
                assert page.locator("#profile-name").input_value() == name
                assert page.locator("#profile-role").input_value() == "archive"
                assert page.locator("#profile-system-unit").is_visible()
                assert page.locator("#profile-system-unit").is_disabled()
                assert page.locator("#profile-system-unit option").count() == 1
                assert page.locator("#profile-system-unit option").inner_text() != "Подразделение отсутствует"
                page.locator("#profile-name").fill(name + " renamed")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.get_by_role("button", name="Сохранить изменения").click()
                assert page.url == employee_url
                assert page.locator("#profile-name").input_value() == name + " renamed"
                assert page.locator(".admin-v6-profile-actions").get_by_role("button").all_inner_texts() == ["Сохранить изменения", "Деактивировать"]
                page.get_by_role("link", name="Полномочия", exact=True).click()
                for permission in ("card_correct", "dashboard_view"):
                    form = page.locator(f'form[action$="/permissions/{permission}"]')
                    for action, opposite in (("Назначить", "Отозвать"), ("Отозвать", "Назначить")):
                        with page.expect_navigation(wait_until="domcontentloaded"):
                            form.get_by_role("button", name=action, exact=True).click()
                        assert page.url == employee_url + "?tab=permissions"
                        assert form.get_by_role("button", name=opposite, exact=True).is_visible()
                page.get_by_role("link", name="Безопасность", exact=True).click()
                page.get_by_role("button", name="Сбросить пароль", exact=True).click()
                reset_dialog = page.locator("#admin-reset-dialog")
                assert reset_dialog.is_visible()
                assert reset_dialog.locator('input[name="admin_password"]').evaluate("(el) => el.required")
                reset_dialog.get_by_role("button", name="Отмена", exact=True).click()
                assert not reset_dialog.is_visible()
                with postgres_chromium.new_context() as employee:
                    employee_page = employee.new_page()
                    _login(employee_page, base_url, login)
                    page.get_by_role("button", name="Сбросить пароль", exact=True).click()
                    reset_dialog.locator('input[name="admin_password"]').fill(PASSWORD)
                    with page.expect_navigation(wait_until="domcontentloaded") as navigation:
                        reset_dialog.get_by_role("button", name="Сгенерировать временный пароль").click()
                    assert "no-store" in navigation.value.headers.get("cache-control", "")
                    assert page.get_by_role("heading", name="Временный пароль").is_visible()
                    temporary = page.locator("main code").inner_text()
                    assert len(temporary) >= 16
                    revoked = employee_page.goto(base_url + "/dashboard")
                    assert revoked is not None and revoked.status == 401
                    assert "text/html" in revoked.headers["content-type"]
                    assert "Сеанс завершён" in employee_page.get_by_role("alert").inner_text()
                    assert employee_page.get_by_role("link", name="Войти").is_visible()
                    assert employee_page.request.get(base_url + "/dashboard").json() == {"detail": "Session revoked"}
                    employee_page.goto(base_url + "/login")
                    employee_page.locator("#username").fill(login)
                    employee_page.locator("#password").fill(temporary)
                    employee_page.get_by_role("button", name="Войти").click()
                    employee_page.wait_for_url("**/password/change*")
                    assert employee_page.get_by_role("heading", name="Установите новый пароль").is_visible()
                    employee_page.locator('input[name="new_password"]').fill(PASSWORD + "-changed")
                    with employee_page.expect_navigation(wait_until="domcontentloaded"):
                        employee_page.get_by_role("button", name="Сохранить пароль").click()
                    assert "/password/change" not in employee_page.url
                    assert employee_page.goto(base_url + "/dashboard").status == 200
                page.goto(employee_url)
                page.get_by_role("link", name="Профиль", exact=True).click()
                page.get_by_role("button", name="Деактивировать", exact=True).click()
                status_dialog = page.locator("#admin-status-dialog")
                status_dialog.get_by_role("button", name="Отмена", exact=True).click()
                assert not status_dialog.is_visible()
                assert page.get_by_role("button", name="Деактивировать", exact=True).is_visible()
                for action, opposite in (("Деактивировать", "Активировать"), ("Активировать", "Деактивировать")):
                    page.get_by_role("button", name=action, exact=True).click()
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        status_dialog.get_by_role("button", name="Подтвердить", exact=True).click()
                    assert page.url == employee_url
                    assert page.get_by_role("button", name=opposite, exact=True).is_visible()
                page.get_by_role("link", name="История изменений", exact=True).click()
                assert page.locator(".admin-v6-user-detail tbody tr").count() >= 4
                assert name + " renamed" in page.locator(".admin-v6-user-detail").inner_text()
                # Leave the disposable account inactive; immutable audit remains.
                page.get_by_role("link", name="Профиль", exact=True).click()
                page.get_by_role("button", name="Деактивировать", exact=True).click()
                with page.expect_navigation(wait_until="domcontentloaded"):
                    status_dialog.get_by_role("button", name="Подтвердить", exact=True).click()
                assert page.get_by_role("button", name="Активировать", exact=True).is_visible()

                # Active employees prevent deactivation of either system unit.
                for kind in ("archive", "central_office"):
                    page.goto(base_url + "/admin/branches?unit=" + kind)
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        page.get_by_role("button", name="Деактивировать", exact=True).click()
                    assert "/admin/branches?unit=" + kind in page.url
                    assert "Сначала отключите пользователей этого подразделения" in page.locator(".flash-error").inner_text()
                    assert page.get_by_role("button", name="Деактивировать", exact=True).is_visible()

                # Exercise real directory mutations in the same authenticated browser.
                def submit_directory():
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        page.get_by_role("button", name="Сохранить", exact=True).click()
                    assert "selected=" in page.url, page.url

                def toggle_directory(confirm=False):
                    for action in ("Деактивировать", "Активировать"):
                        with page.expect_navigation(wait_until="domcontentloaded"):
                            page.get_by_role("button", name=action, exact=True).click()
                            if confirm:
                                page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()
                        assert "selected=" in page.url, page.url
                        opposite = "Активировать" if action == "Деактивировать" else "Деактивировать"
                        assert page.get_by_role("button", name=opposite, exact=True).is_visible()

                page.goto(base_url + "/admin/branches")
                page.get_by_role("link", name="Добавить подразделение").click()
                branch_name = f"V6 branch {suffix}"
                page.locator("#branch-name").fill(branch_name)
                page.locator("#branch-code").fill(f"V6-{suffix}")
                submit_directory()
                page.locator("#branch-name").fill(branch_name + " renamed")
                submit_directory()
                assert page.locator("#branch-name").input_value() == branch_name + " renamed"
                toggle_directory()
                page.get_by_role("link", name="← К списку").click()
                page.locator("#admin-unit-query").fill(branch_name)
                assert page.get_by_role("cell", name=branch_name + " renamed", exact=True).is_visible()

                page.goto(base_url + "/admin/couriers")
                page.get_by_role("link", name="Добавить курьера", exact=True).click()
                courier_name = f"V6 courier {suffix}"
                page.locator("#courier-full-name").fill(courier_name)
                submit_directory()
                page.locator("#courier-full-name").fill(courier_name + " renamed")
                submit_directory()
                assert page.locator("#courier-full-name").input_value() == courier_name + " renamed"
                toggle_directory()

                page.goto(base_url + "/admin/sections?tab=sections")
                page.get_by_role("link", name="Создать секцию", exact=True).click()
                section_name = f"V6 section {suffix}"
                page.locator("#archive-section-name").fill(section_name)
                submit_directory()
                page.locator("#archive-section-name").fill(section_name + " renamed")
                submit_directory()
                assert page.locator("#archive-section-name").input_value() == section_name + " renamed"
                toggle_directory(confirm=True)

                page.goto(base_url + "/admin/sections?tab=shelves")
                page.get_by_role("link", name="Создать полку", exact=True).click()
                page.locator("#shelf-section-name").select_option(section_name + " renamed")
                page.locator("#shelf-name").fill(f"V6 shelf {suffix}")
                submit_directory()
                page.locator("#shelf-name").fill(f"V6 shelf {suffix} renamed")
                submit_directory()
                assert page.locator("#shelf-name").input_value() == f"V6 shelf {suffix} renamed"
                toggle_directory()
                page.get_by_role("link", name="← К списку").click()
                page.locator("#admin-storage-query").fill(section_name)
                assert page.get_by_role("cell", name=f"V6 shelf {suffix} renamed", exact=True).is_visible()
                for key, name, field in (
                    ("shelves", f"V6 shelf {suffix} renamed", "#shelf-name"),
                    ("sections", section_name + " renamed", "#archive-section-name"),
                ):
                    page.goto(base_url + "/admin/sections?tab=" + key)
                    page.locator("#admin-storage-query").fill("")
                    page.screenshot(path=artifact_dir / f"admin-v6-{key}-populated-application.png", full_page=True)
                    row = page.locator("main tbody tr").filter(has=page.get_by_role("cell", name=name, exact=True))
                    row.get_by_role("link", name="Открыть", exact=True).click()
                    assert page.locator(field).input_value() == name
                    page.screenshot(path=artifact_dir / f"admin-v6-{key}-detail-application.png", full_page=True)

                page.goto(base_url + "/admin")
                assert page.locator(".admin-v6-home .workspace-tile strong").all_inner_texts() == expected[1:]
                assert page.locator(".admin-v6-home .workspace-tile").count() == 6
                page.get_by_role("link", name="Аналитика", exact=True).click()
                assert nav.get_by_role("link").all_inner_texts() == ["Аналитика движения", "Хранение"]
                page.get_by_role("link", name="Заявки в работе", exact=False).click()
                assert page.locator("#queue").is_visible()
                page.screenshot(path=artifact_dir / "analytics-queue-application.png", full_page=True)
                boxes_chart = page.locator("#boxes-chart")
                boxes_chart.get_by_text("Значения по периодам", exact=True).click()
                assert boxes_chart.get_by_role("table").get_by_role("row").count() == 8
                page.screenshot(path=artifact_dir / "analytics-history-application.png", full_page=True)
                nav.get_by_role("link", name="Хранение", exact=True).click()
                page.wait_for_url("**/analytics/storage")
                assert nav.get_by_role("link").all_inner_texts() == ["Аналитика движения", "Хранение"]
                assert page.get_by_role("heading", name="Хранение медицинских карт").is_visible()
                assert page.get_by_role("heading", name="Секции архива").is_visible()
                page.screenshot(path=artifact_dir / "analytics-v5-storage-map-application.png", full_page=True)
                page.get_by_role("link", name="Табличный реестр", exact=True).click()
                assert page.get_by_role("region", name="Табличный реестр").is_visible()
                page.screenshot(path=artifact_dir / "analytics-v5-storage-table-application.png", full_page=True)
                page.get_by_role("link", name="Сбросить", exact=True).click()
                assert page.locator("#v5-storage-number").input_value() == ""
                nav.get_by_role("link", name="Аналитика движения", exact=True).click()
                page.get_by_role("link", name="Коробки без размещения", exact=False).click()
                assert page.locator('#v5-storage-filters select[name="placement"]').input_value() == "unplaced"


async def _print_examples(suffix):
    from datetime import date
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from medarchive.adapters.postgresql.models import Card
    from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow

    engine = create_async_engine(DATABASE_URL)
    examples = []
    try:
        async with AsyncSession(engine) as session:
            flow = PostgreSQLShipmentWorkflow(session)
            for role, size, year in (("branch", 1, 2024), ("branch", 72, None),
                                     ("archive", 2, None), ("central", 2, None)):
                actor, location, branch = (await session.execute(text("""
                    SELECT u.id,l.id,u.branch_id FROM users u JOIN locations l
                    ON l.kind=u.role AND l.branch_id IS NOT DISTINCT FROM u.branch_id
                    WHERE u.username=:username AND l.is_active
                """), {"username": f"browser-{role}-{suffix}"})).one()
                if branch:
                    origin = branch
                cards = [Card(service_year=year or 2021 + i % 2, card_number=uuid.uuid4().hex,
                              full_name="Синтетический Пациент " + "А" * 115,
                              date_of_birth=date(1983, 5, 23), phone="+79999990000",
                              origin_branch_id=origin, current_location_id=location, status="active")
                         for i in range(size)]
                session.add_all(cards)
                await session.flush()
                box = await flow.create_box(location_id=location, actor_id=actor,
                                            card_ids=[c.id for c in cards], service_year=year)
                examples.append((role, size, year, box.id, box.box_number))
            await session.commit()
    finally:
        await engine.dispose()
    return examples


@pytest.fixture
async def print_examples(postgres_browser_server):
    if not postgres_browser_server[2]:
        pytest.skip("P05 requires the active schema")
    return await _print_examples(postgres_browser_server[1])


def test_p05_print(postgres_browser_server, print_examples, postgres_chromium, tmp_path):
    import re

    base_url, suffix, _ = postgres_browser_server
    examples = print_examples
    directory = Path(os.environ.get("MEDARCHIVE_UI_ARTIFACTS", tmp_path))
    directory.mkdir(parents=True, exist_ok=True)
    for role, size, year, bid, number in examples:
        page = postgres_chromium.new_page(locale="ru-RU")
        try:
            _login(page, base_url, f"browser-{role}-{suffix}")
            page.add_init_script("window.print = () => { window.readyToPrint = true; }")
            for form in ("label", "register"):
                name = f"p05-{role}-{year or 'mixed'}-{form}"
                response = page.goto(f"{base_url}/boxes/{bid}/{form}")
                assert response.status == 200 and "no-store" in response.headers["cache-control"]
                page.get_by_role("button", name="Печать", exact=True).click()
                page.wait_for_function("window.readyToPrint")
                page.emulate_media(media="print")
                main = page.locator("main")
                assert main.locator("h1").inner_text() == str(number)
                assert ("Browser Test Branch" in main.locator("p").all_inner_texts()) == (role == "branch")
                assert ("2024" in main.locator("p").all_inner_texts()) == bool(year)
                assert "+79999990000" not in page.content() and "1983-05-23" not in page.content()
                assert "23.05.1983" not in page.content()
                assert page.locator("img, svg, canvas, [data-payload]").count() == 0
                assert "MEDARCHIVE:BOX:" not in page.content() and "data:image/" not in page.content()
                if form == "label":
                    assert "Синтетический" not in page.content()
                else:
                    assert main.locator("table").count() > 0
                    for table in main.locator("table").all():
                        headers = ["№", "Номер карты", "ФИО"] + ([] if year else ["Год"])
                        assert table.locator("th").all_inner_texts() == headers
                    assert sorted(main.locator("tbody td:nth-child(4)").all_inner_texts()) == (
                        [] if year else sorted(str(2021 + i % 2) for i in range(size)))
                    assert main.locator("tbody tr").count() == size
                    assert main.locator("strong").inner_text() == f"Всего карт — {size}"
                    assert main.locator("td").last.evaluate("el => el.scrollWidth <= el.clientWidth")
                    assert main.locator("tbody td:nth-child(3)").evaluate_all(
                        "cells => cells.every(el => el.scrollWidth <= el.clientWidth)")
                page.screenshot(path=directory / f"{name}.png", full_page=True)
                pdf = page.pdf(prefer_css_page_size=True, path=directory / f"{name}.pdf")
                page.emulate_media(media="screen")
                pages = len(re.findall(rb"/Type\s*/Page\b", pdf))
                assert pages > 1 if form == "register" and size > 2 else pages == 1
        finally:
            page.close()

    admin = postgres_chromium.new_page()
    try:
        _login(admin, base_url, f"browser-admin-{suffix}")
        url = f"{base_url}/boxes/{examples[0][3]}"
        assert admin.request.get(url + "/register").status == 403
        assert admin.request.get(url + "/label").status == 200
    finally:
        admin.close()


def test_q15_branch_year(postgres_browser_server, postgres_chromium, tmp_path):
    base_url, suffix, target = postgres_browser_server
    assert target
    context = postgres_chromium.new_context(timezone_id="Pacific/Kiritimati", viewport={"width": 1024, "height": 600})
    try:
        page = context.new_page()
        _login(page, base_url, f"browser-branch-{suffix}")
        page.wait_for_url("**/packing")
        field = page.locator('input[name="service_year"]')
        current = int(field.get_attribute("data-year"))
        hint = page.locator("#year-hint")
        assert not hint.count() and "Четыре цифры от" not in page.locator("main").inner_text()
        mode = page.locator('select[name="packing_mode"]')
        field.fill("2")
        mode.select_option("mixed")
        assert field.is_hidden() and field.is_disabled()
        assert field.evaluate("e => !new FormData(e.form).has('service_year') && e.form.checkValidity()")
        mode.select_option("initial")
        assert field.is_visible() and field.input_value() == "2"
        artifact_dir = Path(os.environ.get("MEDARCHIVE_UI_ARTIFACTS", tmp_path))
        artifact_dir.mkdir(parents=True, exist_ok=True)
        for action, accepted in [("Создать коробку", 1900), ("Сохранить год", current)]:
            if accepted == current:
                page.get_by_text("Изменить год", exact=True).click()
            button = page.get_by_role("button", name=action, exact=True)
            for raw in ("", "2", "1899", "01900", "+1900", "1900 ", "2e3", "2000.0", "１９００", str(current + 1)):
                field.fill(raw)
                assert field.evaluate("e => !e.checkValidity() && e.validationMessage.includes('1900')")
            button.click()
            assert field.input_value() == str(current + 1)
            field.fill(str(accepted))
            assert field.evaluate("e => e.checkValidity()")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=artifact_dir / f"q15-{accepted}.png", full_page=True)
            with page.expect_navigation(wait_until="domcontentloaded"):
                button.click()
        page.get_by_text("Изменить год", exact=True).click()
        assert field.input_value() == str(current)
        field.fill(str(current + 1))
        assert not field.evaluate("e => e.checkValidity()")
        # A tab wakes up after midnight. Only the server signal changes its limit.
        page.route("**/packing", lambda route: route.fulfill(json={"year": current + 1, "remaining_ms": 60000}))
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("document.querySelector('[name=service_year]').checkValidity()")
        assert field.get_attribute("data-year") == field.input_value() == str(current + 1)
    finally:
        context.close()
