"""P08-FIX-02. Real PostgreSQL and Chromium, synthetic data only."""
import asyncio
import os
from pathlib import Path
from datetime import date
from uuid import uuid4

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_archive_workflow import PostgreSQLArchiveWorkflow
from medarchive.services.postgresql_grouped_requests import PostgreSQLGroupedRequests
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from tests.q39_workspaces import COURIER, browser_context, workspaces
from tests.test_postgresql_ui_browser_workspaces import DATABASE_URL, _login, postgres_browser_server


@pytest.fixture
async def shelved(workspaces):
    url, suffix, _, _ = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
            actor, branch, archive, shelf = (await db.execute(text("""
                SELECT a.id,b.branch_id,l.id,s.id FROM users a,users b,locations l,archive_shelves s
                WHERE a.username=:a AND b.username=:b AND l.kind='archive'
                AND s.section_name=:section AND s.shelf_name='02'
            """), dict(a="browser-archive-"+suffix, b="browser-branch-"+suffix, section="Q39-"+suffix))).one()
            term = "Тёст" + suffix
            names = [term+"ов Иван Иванович", "Пациент "+term+"овый", "Иван  Иванович "+term+"ов"]
            cards = [Card(service_year=2024, card_number=f"F48-{suffix}-{n:03}",
                          full_name=name, date_of_birth=date(1983, 5, 23), origin_branch_id=branch,
                          current_location_id=archive, status="active") for n, name in enumerate(names)]
            db.add_all(cards)
            await db.flush()
            flow = PostgreSQLShipmentWorkflow(db)
            box = await flow.create_box(location_id=archive, actor_id=actor, card_ids=[c.id for c in cards])
            await PostgreSQLArchiveWorkflow(db).place_box(box_id=box.id, shelf_id=shelf, actor_id=actor)
            return url, suffix, box.box_number, term.replace("ё", "е").upper()
    finally:
        await engine.dispose()


def test_storage_search(shelved, tmp_path):
    url, suffix, number, term = shelved
    with sync_playwright() as pw, browser_context(pw, tmp_path, 100) as context:
        page = context.pages[0]
        _login(page, url, "browser-archive-" + suffix)
        page.goto(url + "/storage?placement=placed")
        page.get_by_role("link", name="Поиск карт").click()
        field = page.locator("#search-q")
        results = page.locator("#search-results")
        with page.expect_response("**/search/results") as response:
            field.fill(term)
        assert response.value.request.method == "POST"
        expect(results.locator(".ci")).to_have_count(3)
        expect(results.locator(".ci-place")).to_have_text(["Q39-" + suffix + " / 02"] * 3)
        expect(results.locator(".ci-ctx")).to_have_text(["в коробке " + number] * 3)
        expect(results.locator(".ci-fio mark")).to_have_text(["Тёст" + suffix] * 3)
        for i, index in enumerate((2, 1, 0)):
            expect(results.locator(".ci").nth(i)).to_contain_text(f"F48-{suffix}-{index:03}")
        field.fill(term + "   иВАНОвич")
        expect(results.locator(".ci")).to_have_count(2)
        field.fill(term[1:])
        expect(results.locator("#state-noresults")).to_be_visible()
        field.press("Escape")
        expect(results.locator("#state-empty")).to_be_visible()
        page.goto(url + "/storage/occupancy?view=table")
        page.fill("#archive-report-search", term+" иванович")
        expect(page.locator("#archive-report-results tbody")).to_contain_text(number)
        context.clear_cookies()
        _login(page, url, "browser-branch-" + suffix)
        page.goto(url + "/search")
        page.fill("#search-q", term)
        expect(results.locator("#state-noresults")).to_be_visible()
        assert page.request.get(url + "/storage/occupancy").status == 403


@pytest.fixture
async def loose_card(workspaces):
    url, suffix, initial, _ = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
            origin, branch = (await db.execute(text("""
                SELECT origin_branch_id,origin_location_id FROM boxes WHERE id=:b
            """), {"b":initial})).one()
            card = Card(service_year=2023, card_number="F49-" + suffix, full_name="Контрольный Пациент",
                        date_of_birth=date(1983, 5, 23), origin_branch_id=origin,
                        current_location_id=branch, status="active")
            db.add(card)
            await db.flush()
            return url, suffix, card.id, card.card_number, branch
    finally:
        await engine.dispose()


def test_branch_packing_to_external_custody(loose_card, tmp_path):
    url, suffix, card, number, _ = loose_card
    with sync_playwright() as pw, browser_context(pw, tmp_path, 100) as context:
        page = context.pages[0]
        page.set_default_timeout(10000)
        _login(page, url, "browser-branch-" + suffix)
        for query in ("паци", "ПАЦ   кон", "Контр"):
            response = page.request.post(url + "/search/results", form={"query":query})
            assert response.status == 200 and number in response.text()
        for query in ("ациент", number, "%", "_"):
            response = page.request.post(url + "/search/results", form={"query":query})
            assert response.status == 200 and 'id="state-noresults"' in response.text()
        page.goto(url + "/packing")
        page.select_option("[name=packing_mode]", "mixed")
        page.click('form[action="/packing/new-box"] button')
        page.click('[data-branch-toggle="search-panel"]')
        page.fill("#packing-query", "ациент")
        expect(page.locator("#search-results")).to_contain_text(number)
        page.fill("#packing-query", number)
        expect(page.locator("#search-results")).to_contain_text(number)
        page.click('#search-results form[action="/packing/add-existing"] button')
        expect(page.locator(".branch-chip")).to_contain_text("1 карта")
        page.goto(url + "/transfer")
        page.check("[data-mode=mixed]")
        page.select_option("#batch-courier", label=COURIER)
        page.get_by_role("button", name="Подготовить отправление").click()
        handover = page.locator('.branch-draft-card form[action$="/handover"]')
        sid = handover.get_attribute("action").split("/")[-2]
        handover.locator("button").click()
        modal = page.locator("dialog[open]")
        confirm = modal.get_by_role("button", name="Подтвердить", exact=True)
        expect(modal).to_contain_text(COURIER)
        confirm.click()
        expect(handover).to_have_count(0)
        context.clear_cookies()
        _login(page, url, "browser-central-" + suffix)
        page.goto(url + f"/receive?selected_shipment={sid}")
        page.fill("[name=actual_count]", "1")
        page.click('form[action="/receive/box"] button')
        expect(modal).to_contain_text("коробка списана")
        confirm.click()
        expect(page.locator(".flash-success")).to_contain_text("Карты извлечены")
        page.get_by_role("link", name="Внешнее хранение", exact=True).last.click()
        page.locator(f'a[href="/central/custody?selected_card={card}"]').click()
        page.click("#co-external-open")
        page.select_option("#co-external-target", "at_court")
        page.fill("#co-external-form textarea", "Синтетическая передача")
        page.click("#co-external-form .btn-primary")
        confirm.click()
        expect(page.locator("[data-state=at_court]")).to_contain_text("На внешнем хранении")
        page.goto(url + f"/shipments/{sid}")
        expect(page.locator(".shipment-manifest-group")).to_contain_text(number)
        expect(page.locator(".receipt-correction")).to_have_count(0)


async def user_id(db, role, suffix):
    return await db.scalar(text("SELECT id FROM users WHERE username=:u"), {"u":f"browser-{role}-{suffix}"})


async def test_competing_central_receipt_and_custody(loose_card):
    _, suffix, card, _, branch = loose_card
    engine = create_async_engine(DATABASE_URL)

    async def race(*commands):
        barrier = asyncio.Barrier(2)

        async def submit(sql, actor):
            async with AsyncSession(engine) as db, db.begin():
                await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
                await barrier.wait()
                result = await db.scalar(text(sql), dict(a=actor, s=sid, b=box, c=card, e=event, key=uuid4()))
                return result["result_code"]

        results = await asyncio.wait_for(asyncio.gather(*(submit(*args) for args in commands)), timeout=20)
        assert results.count("success") == 1, results
        return results

    try:
        async with AsyncSession(engine) as db, db.begin():
            sender = await user_id(db, "branch", suffix)
            office = await user_id(db, "central", suffix)
            peer = await db.scalar(text("""
                INSERT INTO users(username,password_hash,full_name,role,is_active)
                VALUES(:name,'x','Второй получатель','central_office',true) RETURNING id
            """), {"name":"co-" + suffix})
            central = await db.scalar(text("SELECT id FROM locations WHERE kind='central_office'"))
            courier = await db.scalar(text("SELECT id FROM couriers WHERE full_name=:n"), {"n":COURIER})
            flow = PostgreSQLShipmentWorkflow(db)
            box = (await flow.create_box(location_id=branch, actor_id=sender, card_ids=[card])).id
            sid = (await flow.create_draft(from_location_id=branch, to_location_id=central,
                                           issued_by=sender, courier_id=courier)).id
            await flow.add_box(shipment_id=sid, box_id=box, actor_id=sender)
            await flow.hand_over(shipment_id=sid, actor_id=sender)
        event = None
        accept = "SELECT medarchive_receive_box_command(:a,:s,:b,1,false,:key,:key)"
        assert sorted(await race((accept, office), (accept, peer))) == ["receipt", "success"]
        async with AsyncSession(engine) as db:
            event = (await db.execute(text("""
                SELECT id FROM domain_events WHERE aggregate_id=:s AND event_type='shipment.box_received'
            """), {"s":sid})).scalar_one()
        correct = "SELECT medarchive_shipment_discrepancy_command(:a,'correct',:s,:b,NULL,'wrong_box',:e,:key,:key)"
        custody = "SELECT medarchive_external_custody_command(:a,:c,'at_court','Суд','UAT',:key,:key)"
        codes = await race((correct, office), (custody, peer))
        async with AsyncSession(engine) as db:
            state = (await db.execute(text("""
                SELECT b.status,c.custody_status,b.current_shipment_id,c.current_shipment_id,
                  (SELECT count(*) FROM box_card_memberships WHERE box_id=:b AND removed_at IS NULL),
                  (SELECT count(*) FROM box_receipt_invalidations WHERE receipt_event_id=:e),
                  (SELECT count(*) FROM domain_events WHERE aggregate_id=:b AND event_type='box.auto_written_off')
                FROM cards c,boxes b WHERE c.id=:c AND b.id=:b
            """), dict(b=box, c=card, e=event))).one()
            if codes[0] == "success":
                assert codes[1] == "balance"
                assert state == ("active", "available", sid, sid, 1, 1, 1)
            else:
                assert codes[0] == "box"
                assert state == ("written_off", "at_court", None, None, 0, 0, 1)
    finally:
        await engine.dispose()


@pytest.fixture
async def pending_request(workspaces):
    url, suffix, initial, _ = workspaces
    engine = create_async_engine(DATABASE_URL)
    try:
        async with AsyncSession(engine) as db, db.begin():
            origin = await db.scalar(text("SELECT origin_branch_id FROM boxes WHERE id=:b"), {"b":initial})
            archive = await db.scalar(text("SELECT id FROM locations WHERE kind='archive'"))
            cards = [Card(service_year=2024, card_number=f"F46-{suffix}-{n:03}", full_name=f"Пример Выбор {n}",
                          date_of_birth=date(1983, 5, 23), origin_branch_id=origin,
                          current_location_id=archive, status="active") for n in range(200)]
            db.add_all(cards)
            await db.flush()
            service = PostgreSQLGroupedRequests(db)
            author = await user_id(db, "branch", suffix)
            worker = await user_id(db, "archive", suffix)
            rid = await service.create_draft(actor_id=author, card_ids=[c.id for c in cards])
            await service.submit(request_id=rid, actor_id=author)
            await service.start_processing(request_id=rid, actor_id=worker)
            items = list(await db.scalars(text("SELECT id FROM archive_request_items WHERE request_id=:r"),
                                          {"r":rid}))
            await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
            for actor, chosen, code in [(author, items, "scope"), (worker, [*items[:-1], uuid4()], "item"),
                                        (worker, [items[0], items[0]], "selection")]:
                result = await db.scalar(text("""
                    SELECT medarchive_grouped_found_command(:a,:r,CAST(:items AS uuid[]),:key,:key)
                """), dict(a=actor, r=rid, items=chosen, key=uuid4()))
                assert result["result_code"] == code
            return url, suffix, rid
    finally:
        await engine.dispose()


def test_select_available_200(pending_request, tmp_path):
    url, suffix, rid = pending_request
    out = Path(os.getenv("MEDARCHIVE_P08_ARTIFACTS", tmp_path))
    out.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw, browser_context(pw, tmp_path / "profile", 150) as context:
        page = context.pages[0]
        page.set_viewport_size({"width":1024, "height":600})
        _login(page, url, "browser-archive-" + suffix)
        page.goto(url + f"/requests/archive/grouped?selected_request={rid}")
        items = page.locator("input[form=found]")
        selected = page.locator("input[form=found]:checked")
        all_found = page.locator("#all-found")
        submit = page.locator("#found button[type=submit]")
        expect(items).to_have_count(200)
        expect(submit).to_be_disabled()
        items.last.evaluate("el => el.disabled = true")
        all_found.press("Space")
        expect(selected).to_have_count(199)
        expect(items.last).not_to_be_checked()
        all_found.press("Space")
        expect(selected).to_have_count(0)
        items.last.evaluate("el => el.disabled = false")
        all_found.check()
        expect(selected).to_have_count(200)
        items.first.uncheck()
        expect(all_found).to_have_js_property("indeterminate", True)
        expect(submit).to_contain_text("(199)")
        page.click("#clear-found")
        expect(all_found).to_have_js_property("indeterminate", False)
        expect(submit).to_be_disabled()
        all_found.press("Space")
        expect(submit).to_contain_text("(200)")
        page.screenshot(path=out / "found-200-150.png")
        submit.click()
        modal = page.locator("dialog[open]")
        expect(modal).to_contain_text("Количество — 200")
        modal.get_by_role("button", name="Подтвердить").click()
        expect(page.locator("#prepare-issue")).to_be_visible(timeout=15000)
        expect(items).to_have_count(0)
        expect(all_found).to_have_count(0)
        expect(page.locator(".issue-table tbody tr")).to_have_count(200)
