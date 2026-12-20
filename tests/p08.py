"""Owner UAT P08. Run on a separate, migrated PostgreSQL database."""
import asyncio
from datetime import date
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card, User
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.final_matrix import measure
from tests.printing import capture, preview
from tests.q39_workspaces import COURIER, browser_context, workspaces
from tests.test_postgresql_ui_browser_workspaces import DATABASE_URL, _login, postgres_browser_server


@pytest.fixture
async def issue(workspaces):
    url, suffix, _, _ = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            ids = {role: await db.scalar(text("SELECT id FROM users WHERE username=:u"),
                                         {"u": f"browser-{role}-{suffix}"})
                   for role in ("branch", "archive", "central")}
            origin = await db.scalar(text("SELECT branch_id FROM users WHERE id=:id"), {"id": ids["branch"]})
            archive, central = [await db.scalar(text("SELECT id FROM locations WHERE kind=:k AND is_active"),
                                                {"k": k}) for k in ("archive", "central_office")]
            courier = await db.scalar(text("SELECT id FROM couriers WHERE full_name=:n"), {"n": COURIER})
            shelf = await db.scalar(text("SELECT id FROM archive_shelves WHERE section_name=:n AND shelf_name='02'"),
                                    {"n": "Q39-" + suffix})
            cards = [Card(service_year=2024, card_number=f"P08-{suffix}-{n:03}",
                          full_name=f"Синтетический Пациент {n:03}" + (" Я" * 50 if n == 1 else ""),
                          date_of_birth=date(1983, 5, 23), origin_branch_id=origin,
                          current_location_id=archive, status="active") for n in range(201)]
            db.add_all(cards)
            await db.flush()
            flow = PostgreSQLShipmentWorkflow(db)
            box = await flow.create_box(location_id=archive, actor_id=ids["archive"], card_ids=[cards[0].id])
            await PostgreSQLArchiveWorkflow(db).place_box(box_id=box.id, shelf_id=shelf, actor_id=ids["archive"])
            co_box = await flow.create_box(location_id=central, actor_id=ids["central"])
            service = PostgreSQLGroupedRequests(db)
            for batch, role in [(cards[-1:], "central"), (cards[:-1], "branch")]:
                rid = await service.create_draft(actor_id=ids[role], card_ids=[c.id for c in batch])
                await service.submit(request_id=rid, actor_id=ids[role])
                await service.start_processing(request_id=rid, actor_id=ids["archive"])
                pending = list(await db.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r AND status='pending'"),
                                                   {"r": rid}))
                await service.confirm_found(request_id=rid, actor_id=ids["archive"], item_ids=pending)
                if role == "branch":
                    # The first location must survive re-extraction from a different box.
                    alternate = await flow.create_box(location_id=archive, actor_id=ids["archive"])
                    item = await db.scalar(text("""
                        SELECT id FROM archive_request_items WHERE request_id=:r AND card_id=:c
                    """), dict(r=rid, c=cards[0].id))
                    args = dict(actor_id=ids["archive"], request_id=rid, item_id=item)
                    await service.remove_item(**args, target_box_id=alternate.id, comment="Проверка хранения")
                    await service.restore_item(**args, source_box_id=alternate.id)
                else:
                    sid = await service.create_fulfillment_draft(request_id=rid, actor_id=ids["archive"], courier_id=courier)
                    await service.handover(shipment_id=sid, actor_id=ids["archive"])
                await db.commit()
            expected = [[str(i), c.card_number, c.full_name] for i, c in enumerate(cards[:-1], 1)]
            return url, suffix, rid, co_box.id, box.box_number, alternate.box_number, expected, sid, ids["central"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_competing_receipts(issue):
    """Two distinct runtime commands see one physical transfer, even at commit."""
    sid, actor = issue[-2:]
    engine = create_async_engine(DATABASE_URL)
    barrier = asyncio.Barrier(2)

    async def accept():
        async with AsyncSession(engine) as db, db.begin():
            await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
            await barrier.wait()
            result = await db.scalar(text("""
                SELECT medarchive_issue_receipt_command(:a,:s,1,false,NULL,NULL,:key,:key)
            """), dict(a=actor, s=sid, key=uuid4()))
            return result["result_code"]

    try:
        codes = await asyncio.wait_for(asyncio.gather(accept(), accept()), timeout=20)
        assert sorted(codes) == ["receipt", "success"]
        async with AsyncSession(engine) as db:
            assert await db.scalar(text("""
                SELECT count(*) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.received'
            """), dict(s=sid)) == 1
            assert await db.scalar(text("""
                SELECT count(*) FROM command_ledger WHERE command_type='shipment.issue_count'
                AND result_envelope->'result_payload'->>'shipment_id'=:s
            """), dict(s=str(sid))) == 1
    finally:
        await engine.dispose()


def test_large_request_and_print(issue, tmp_path):
    url, suffix, rid, co_box, number, returned, expected, sid, _ = issue
    out = Path(os.getenv("MEDARCHIVE_P08_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    failures, errors = [], []
    with sync_playwright() as pw, (out / "matrix.jsonl").open("w") as log:
        for zoom in (125, 150, 100):
            with browser_context(pw, tmp_path / str(zoom), zoom) as context:
                context.on("weberror", lambda e: errors.append(str(e.error)))
                page = context.pages[0]
                _login(page, url, "browser-central-" + suffix)
                page.goto(url + f"/central/packing?box_id={co_box}")
                tools = page.locator(".co-pack-tools .btn")
                expect(tools).to_have_count(3)
                for area in (".co-pack-tools", ".co-pack-tools .ma-print-actions"):
                    bar = page.locator(area)
                    expect(bar).to_have_css("gap", "12px")
                    expect(bar).to_have_css("align-items", "center")
                    expect(bar).to_have_css("flex-wrap", "wrap")
                measure(page, out, log, zoom, "co-packing", failures)
                page.goto(url + f"/central/receive/grouped?selected_shipment={sid}")
                page.fill("[name=actual_count]", "1")
                page.select_option("[name=composition_mismatch]", "true")
                page.click('form[action="/receive/issue"] button')
                page.locator("dialog[open]").get_by_role("button", name="Подтвердить").click()
                expect(page.get_by_text("Отправление не принято", exact=False)).to_be_visible()
                measure(page, out, log, zoom, "co-mismatch", failures)
                context.clear_cookies()
                _login(page, url, "browser-archive-" + suffix)
                page.goto(url + f"/requests/archive/grouped?selected_request={rid}")
                rows = page.locator(".issue-table tbody tr")
                expect(rows).to_have_count(200)
                expect(rows.first.locator("td").nth(1)).to_contain_text(number)
                expect(page.locator("#cancel-dialog label").first).to_contain_text(f"по умолчанию {returned}")
                expect(rows.first).to_contain_text("Q39-" + suffix + " / 02")
                expect(rows.last.locator("td > select")).to_have_count(1)
                page.locator(".issue-table").focus()
                measure(page, out, log, zoom, "archive-200", failures)
                if zoom == 100:
                    form = page.locator("#prepare-issue")
                    expect(form.locator("select")).to_have_count(1)
                    form.locator("select").select_option(label=COURIER)
                    form.get_by_role("button", name="Подготовить единое отправление").click()
                    link = page.get_by_role("link", name="Печать реестра", exact=True)
                    preview(page, url + link.get_attribute("href"))
                    assert not page.locator("img, svg, canvas, [data-payload]").count()
                    heading = page.locator("main .heading").inner_text()
                    for value in ("Отправление №", "Заявка P09-", "Получатель — Browser Test Branch"):
                        assert value in heading
                    assert "короб" not in heading.lower() and "Отправитель" not in heading
                    assert page.locator("main tbody tr").evaluate_all(
                        "rows => rows.map(row => Array.from(row.cells, cell => cell.textContent))") == expected
                    expect(page.locator("main strong")).to_have_text("Всего карт — 200")
                    metrics = capture(page, out, "archive-issue")
                    assert len(metrics) > 1 and sum(p["rows"] for p in metrics) == 200
                    (out / "pages.json").write_text(json.dumps(metrics))
    assert not errors, errors
    assert not failures, failures[:2]


@pytest.fixture
async def picking(workspaces):
    url, suffix, initial, _ = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
            actors = dict((await db.execute(text("""
                SELECT role,id FROM users WHERE username LIKE :suffix
            """), {"suffix": "browser-%-" + suffix})).all())
            origin, branch = (await db.execute(text("""
                SELECT origin_branch_id,origin_location_id FROM boxes WHERE id=:b
            """), {"b": initial})).one()
            archive, central = [await db.scalar(text("SELECT id FROM locations WHERE kind=:k AND is_active"),
                                                {"k": k}) for k in ("archive", "central_office")]
            courier = await db.scalar(text("SELECT id FROM couriers WHERE full_name=:n"), {"n": COURIER})
            shelf = await db.scalar(text("SELECT id FROM archive_shelves WHERE section_name=:s AND shelf_name='02'"),
                                    {"s": "Q39-" + suffix})
            cards = [Card(service_year=2024, card_number=f"Ф-{suffix[:5]}-{n}", full_name=f"Пример Карта {n}",
                          date_of_birth=date(1983, 5, 23), origin_branch_id=origin,
                          current_location_id=loc, status="active") for n, loc in
                     enumerate([archive, archive, archive, archive, branch, central, archive])]
            # F48: the same unique word occurs at three different FIO positions.
            token = "Тёст" + suffix
            cards[0].full_name = f"{token} Иван Иванович"
            cards[1].full_name = f"Пациент {token} Иванович"
            cards[2].full_name = f"Пациент Иван {token}"
            cards[-1].full_name = "fixture" + suffix
            peer = User(username=f"peer-{suffix}", password_hash="x", full_name="Второй архивариус",
                        role="archive", is_active=True)
            db.add_all([peer, *cards])
            await db.flush()
            flow = PostgreSQLShipmentWorkflow(db)
            worker = actors["archive"]
            office = actors["central_office"]
            box = await flow.create_box(location_id=archive, actor_id=worker, card_ids=[c.id for c in cards[:3]])
            await PostgreSQLArchiveWorkflow(db).place_box(box_id=box.id, shelf_id=shelf, actor_id=worker)
            mixed = await flow.create_box(location_id=branch, actor_id=actors["branch"], card_ids=[cards[4].id])
            co_box = await flow.create_box(location_id=central, actor_id=office, card_ids=[cards[5].id])
            service = PostgreSQLGroupedRequests(db)
            retained = await flow.create_box(location_id=archive, actor_id=worker, card_ids=[cards[-1].id])
            missing = await service.create_draft(actor_id=office, card_ids=[cards[-1].id])
            await service.submit(request_id=missing, actor_id=office)
            await service.start_processing(request_id=missing, actor_id=worker)
            item = await db.scalar(text("SELECT id FROM archive_request_items WHERE request_id=:r"), {"r":missing})
            await service.mark_not_found(request_id=missing, actor_id=worker, item_id=item)
            for actor, batch in [(office, cards[3:4]), (actors["branch"], cards[:3])]:
                rid = await service.create_draft(actor_id=actor, card_ids=[c.id for c in batch])
                await service.submit(request_id=rid, actor_id=actor)
                await service.start_processing(request_id=rid, actor_id=worker)
                items = list(await db.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r"),
                                              {"r": rid}))
                if actor == office:
                    await service.confirm_found(request_id=rid, actor_id=worker, item_ids=items)
                    sid = await service.create_fulfillment_draft(request_id=rid, actor_id=worker, courier_id=courier)
                    await service.handover(shipment_id=sid, actor_id=worker)
                    await flow.receive_issue(shipment_id=sid, actor_id=office, actual_count=1)
            return dict(url=url, suffix=suffix, rid=rid, box=box.id, number=box.box_number, sid=sid,
                        actor=worker, peer=peer.id, retained=retained.box_number,
                        items=items, courier=courier, mixed=mixed.box_number, co_box=co_box.id)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_competing_picking_and_handover(picking):
    engine = create_async_engine(DATABASE_URL)
    actor, rid, items = picking["actor"], picking["rid"], picking["items"]

    async def race(statement, *, second=actor, **values):
        barrier = asyncio.Barrier(2)

        async def submit(user):
            async with AsyncSession(engine) as db, db.begin():
                await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
                await barrier.wait()
                result = await db.scalar(text(statement), dict(a=user, r=rid, key=uuid4(), **values))
                return result

        rows = await asyncio.wait_for(asyncio.gather(submit(actor), submit(second)), timeout=20)
        successes = [r for r in rows if r["result_code"] == "success"]
        assert len(successes) == 1, rows
        return successes[0]["result_payload"]

    try:
        assert (await race("SELECT medarchive_grouped_found_command(:a,:r,CAST(:items AS uuid[]),:key,:key)",
                           items=items, second=picking["peer"]))["count"] == 3
        draft = await race("SELECT medarchive_grouped_fulfill_command(:a,'create',:r,NULL,:c,:key,:key)",
                           c=picking["courier"])
        sid = draft["shipment_id"]
        await race("SELECT medarchive_grouped_fulfill_command(:a,'handover',NULL,:s,NULL,:key,:key)", s=sid)
        async with AsyncSession(engine) as db:
            assert await db.scalar(text("""
                SELECT count(*) FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.handed_over'
            """), {"s": sid}) == 1
            assert await db.scalar(text("SELECT count(*) FROM shipments WHERE request_id=:r"), {"r": rid}) == 1
    finally:
        await engine.dispose()


@pytest.mark.parametrize("zoom", [100, 125, 150])
def test_picking_and_dispatch_ui(picking, tmp_path, zoom):
    out = Path(os.getenv("MEDARCHIVE_P08_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    url, suffix = picking["url"], picking["suffix"]
    failures, errors = [], []
    with sync_playwright() as pw, browser_context(pw, tmp_path / "profile", zoom) as context, (
        out / f"matrix-{zoom}.jsonl"
    ).open("w") as log:
        context.on("weberror", lambda e: errors.append(str(e.error)))
        page = context.pages[0]
        page.set_default_timeout(10000)

        def shot(name):
            measure(page, out, log, zoom, name, failures)

        def login(role):
            context.clear_cookies()
            _login(page, url, "browser-" + role + "-" + suffix)

        def confirm():
            page.locator("dialog[open]").get_by_role("button", name="Подтвердить", exact=True).click()

        login("branch")
        page.goto(url + "/transfer")
        expect(page.locator("select[name=to_location_id]")).to_have_count(0)
        initial = page.locator("[data-mode=initial]")
        mixed = page.locator("[data-mode=mixed]")
        initial.check()
        expect(mixed).to_be_disabled()
        page.click("[data-clear-choice]")
        mixed.check()
        expect(initial).to_be_disabled()
        expect(page.locator("#batch-destination")).to_contain_text("Центральный офис")
        page.select_option("#batch-courier", label=COURIER)
        shot("branch-auto")
        page.get_by_role("button", name="Подготовить отправление").click()
        draft = page.locator(".branch-draft-card")
        expect(draft).to_contain_text(picking["mixed"])
        draft.get_by_role("button", name="Обновить черновик").click()
        expect(draft.get_by_role("checkbox")).to_have_count(1)
        draft.get_by_role("button", name="Закрыть").click()
        sent = draft.locator('form[action$="/handover"]').get_attribute("action").split("/")[-2]
        draft.get_by_role("button", name="Передать курьеру").click()
        modal = page.locator("dialog[open]")
        for value in (COURIER, "Центральный офис", "Коробок — 1"):
            expect(modal).to_contain_text(value)
        shot("branch-handover")
        confirm()
        expect(draft).to_have_count(0)

        login("central")
        page.goto(url + f"/receive?selected_shipment={sent}")
        page.fill('form[action="/receive/box"] [name=actual_count]', "1")
        page.click('form[action="/receive/box"] button')
        with page.expect_navigation():
            confirm()
        page.goto(url + f"/shipments/{sent}")
        page.get_by_text("Исправить ошибочную приёмку").click()
        page.locator(".receipt-correction select").select_option(index=1)
        page.locator(".receipt-correction select").focus()
        shot("co-box-correction")
        page.goto(url + f"/shipments/{picking['sid']}")
        page.get_by_text("Исправить ошибочную приёмку").click()
        page.fill(".receipt-correction textarea", "Контрольная сверка")
        shot("co-correction")
        page.goto(url + "/central/transfer")
        page.check(f'#co-dispatch input[value="{picking["co_box"]}"]')
        page.select_option("#co-dispatch select", label=COURIER)
        shot("co-prepare")
        page.click("#co-draft-submit")
        incoming = page.locator('form[action$="/handover"]').get_attribute("action").split("/")[-2]
        page.get_by_role("button", name="Передать курьеру").click()
        for value in (COURIER, "Архив", "Коробок — 1"):
            expect(modal).to_contain_text(value)
        shot("co-handover")
        confirm()
        expect(page.get_by_role("button", name="Передать курьеру")).to_have_count(0)

        login("archive")
        page.goto(url + f"/receive?selected_shipment={incoming}")
        page.get_by_text("По реестру карт", exact=False).click()
        registry = page.locator(".compact-cards")
        expect(registry.locator("tbody tr")).to_have_count(1)
        registry.focus()
        shot("archive-incoming")
        # F48: enter the normal card search from Storage, not a bypass URL.
        page.goto(url + "/storage")
        page.get_by_role("link", name="Поиск карт", exact=True).click()
        q = page.locator("#search-q")
        q.fill("ТЕСТ" + suffix)
        rows = page.locator("#search-results .ci")
        expect(rows).to_have_count(3)
        for row in rows.all():
            expect(row).to_contain_text(picking["number"])
            expect(row).to_contain_text("Q39-" + suffix + " / 02")
            expect(row.locator("mark")).to_have_text("Тёст" + suffix)
        # Sorted by the existing normalized FIO order.
        names = rows.locator(".ci-fio").all_text_contents()
        assert names == sorted(names, key=lambda value: value.lower().replace("ё", "е"))
        q.fill("ИВАН ТЕСТ" + suffix)
        expect(rows).to_have_count(3)
        q.fill("ЕСТ" + suffix)
        expect(page.locator("#state-noresults")).to_be_visible()
        page.goto(url + f"/requests/archive/grouped?selected_request={picking['rid']}")
        checks = page.locator("input[form=found]")
        expect(checks).to_have_count(3)
        master = page.locator("#select-found")
        expect(master).not_to_be_checked()
        master.check()
        expect(page.locator("input[form=found]:checked")).to_have_count(3)
        expect(page.locator("#found button[type=submit]")).to_have_text("Подтвердить найденные (3)")
        master.uncheck()
        expect(page.locator("input[form=found]:checked")).to_have_count(0)
        expect(page.locator("#found button[type=submit]")).to_be_disabled()
        checks.nth(0).check()
        assert master.evaluate("(el) => el.indeterminate")
        checks.nth(1).check()
        assert master.evaluate("(el) => el.indeterminate")
        shot("archive-pending")
        page.click("#found button[type=submit]")
        expect(modal).to_contain_text("Количество — 2")
        confirm()
        expect(checks).to_have_count(1)
        expect(master).not_to_be_checked()
        master.check()
        expect(page.locator("input[form=found]:checked")).to_have_count(1)
        page.locator("#clear-found").click()
        expect(master).not_to_be_checked()
        expect(page.locator("#prepare-issue")).to_have_count(0)
        result = page.locator(".issue-table tbody tr").last.locator("td > select")
        result.select_option(label="Не найдена")
        confirm()
        expect(page.locator("#prepare-issue")).to_be_visible()
        page.goto(url + f"/storage?box_id={picking['box']}")
        expect(page.locator("#repack-dialog")).to_contain_text("Не найдена")
        shot("archive-storage")
        page.goto(url + "/requests/archive/grouped?register=missing")
        row = page.locator("article").filter(has_text=picking["number"]).filter(has_text="Исправить в заявке")
        expect(row).to_contain_text("Последнее известное хранение")
        shot("archive-missing")
        row.get_by_role("link", name="Исправить в заявке").click()
        form = page.locator("#prepare-issue")
        form.locator("select").select_option(label=COURIER)
        form.locator("button").click()
        link = page.get_by_role("link", name="Состав отправления")
        old = link.get_attribute("href")
        page.get_by_role("button", name="Вернуть к обработке").click()
        shot("archive-reopen")
        confirm()
        expect(page.locator(f'a[href="{old}"]')).to_contain_text("Черновик")
        result.select_option(label="Исправить: готова")
        expect(modal.locator("select")).to_have_count(0)
        shot("archive-restore")
        confirm()
        form.locator("select").select_option(label=COURIER)
        form.locator("button").click()
        assert old != link.get_attribute("href")
        page.get_by_role("button", name="Передать все карты курьеру").click()
        for value in (COURIER, "Browser Test Branch", "Карт — 3"):
            expect(modal).to_contain_text(value)
        shot("archive-handover")
        confirm()
        expect(page.locator("#change-courier")).to_have_count(0)
        search = url + "/search?query=fixture" + suffix
        page.goto(search)
        card = page.locator("#card-sec .ci")
        for value in ("Не найдена", "Последнее известное хранение", picking["retained"]):
            expect(card).to_contain_text(value)
        shot("archive-search")
        page.goto(url + "/requests/archive/grouped?register=missing")
        closed = page.locator("article").filter(has_text="fixture" + suffix)
        expect(closed).to_contain_text("Завершена")
        closed.get_by_role("button", name="Карта найдена").click()
        shot("archive-locate")
        confirm()
        expect(page.get_by_text("Хранение подтверждено.")).to_be_visible()
        expect(closed).to_have_count(0)
        page.goto(search)
        expect(card).to_contain_text(picking["retained"])
        expect(card).not_to_contain_text("Не найдена")
        login("branch")
        page.goto(url + "/receive")
        expect(page.locator(".receipt-shipment .badge-in_transit").first).to_have_text("В пути")
        shot("branch-incoming")
    assert not errors, errors
    assert not failures, failures[:2]


@pytest.fixture
async def pending_large_request(workspaces):
    """F46: a real processing request with 200 selectable positions."""
    url, suffix, _, _ = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
            ids = {role: await db.scalar(text("SELECT id FROM users WHERE username=:u"),
                                         {"u": f"browser-{role}-{suffix}"})
                   for role in ("branch", "archive")}
            origin = await db.scalar(text("SELECT branch_id FROM users WHERE id=:id"), {"id": ids["branch"]})
            archive = await db.scalar(text("SELECT id FROM locations WHERE kind='archive' AND is_active"))
            cards = [Card(service_year=2024, card_number=f"F46-{suffix}-{n:03}",
                          full_name=f"Синтетический Пациент {n:03}",
                          date_of_birth=date(1983, 5, 23), origin_branch_id=origin,
                          current_location_id=archive, status="active") for n in range(200)]
            db.add_all(cards)
            await db.flush()
            service = PostgreSQLGroupedRequests(db)
            rid = await service.create_draft(actor_id=ids["branch"], card_ids=[c.id for c in cards])
            await service.submit(request_id=rid, actor_id=ids["branch"])
            await service.start_processing(request_id=rid, actor_id=ids["archive"])
            return url, suffix, rid
    finally:
        await engine.dispose()


def test_f46_large_selection_and_f47_courier_layout(pending_large_request, tmp_path):
    url, suffix, rid = pending_large_request
    with sync_playwright() as pw, browser_context(pw, tmp_path / "profile", 100) as context:
        page = context.pages[0]
        page.set_viewport_size(dict(width=1536, height=864))
        _login(page, url, "browser-archive-" + suffix)
        page.goto(url + f"/requests/archive/grouped?selected_request={rid}")
        master = page.locator("#select-found")
        checks = page.locator("input[form=found]")
        selected = page.locator("input[form=found]:checked")
        submit = page.locator("#found button[type=submit]")
        expect(checks).to_have_count(200)
        expect(master).to_be_enabled()
        master.focus()
        page.keyboard.press("Space")
        expect(master).to_be_checked()
        expect(selected).to_have_count(200)
        expect(submit).to_have_text("Подтвердить найденные (200)")
        checks.first.uncheck()
        assert master.evaluate("(el) => el.indeterminate")
        expect(selected).to_have_count(199)
        checks.first.check()
        expect(master).to_be_checked()
        assert not master.evaluate("(el) => el.indeterminate")
        page.locator("#clear-found").click()
        expect(selected).to_have_count(0)
        expect(master).not_to_be_checked()
        expect(submit).to_be_disabled()
        master.check()
        submit.click()
        modal = page.locator("dialog[open]")
        expect(modal).to_contain_text("Количество — 200")
        modal.get_by_role("button", name="Подтвердить", exact=True).click()
        expect(checks).to_have_count(0)
        expect(master).to_have_count(0)
        form = page.locator("#prepare-issue")
        select = form.locator("select")
        button = form.locator("button")
        select.select_option(label=COURIER)
        expect(select.locator("option:checked")).to_have_text(COURIER)
        select.focus()
        page.keyboard.press("Tab")
        expect(button).to_be_focused()
        # At ordinary desktop width the courier and the prepare action align.
        a, b = select.bounding_box(), button.bounding_box()
        assert abs(a["y"] + a["height"]/2 - b["y"] - b["height"]/2) <= 2
        assert a["x"] + a["width"] <= b["x"]
        # At narrow width the controls may wrap, but neither can overlap or
        # extend outside its action form.
        page.set_viewport_size(dict(width=560, height=800))
        a, b, parent = select.bounding_box(), button.bounding_box(), form.bounding_box()
        assert all(rect["x"] >= parent["x"]-1 and
                   rect["x"] + rect["width"] <= parent["x"] + parent["width"]+1
                   for rect in (a, b))
        assert (a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"]
                or a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"])
