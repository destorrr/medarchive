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

from medarchive.adapters.postgresql.models import Card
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
                    page.get_by_role("button", name="Подготовить единое отправление").click()
                    modal = page.locator("#draft-dialog")
                    expect(modal.locator("select")).to_have_count(1)
                    modal.locator("select").select_option(label=COURIER)
                    modal.get_by_role("button", name="Подтвердить").click()
                    link = page.get_by_role("link", name="Печать реестра", exact=True)
                    preview(page, url + link.get_attribute("href"))
                    assert not page.locator("img, svg, canvas, [data-payload]").count()
                    heading = page.locator("main .heading").inner_text()
                    for value in ("Отправление №", "Заявка P09-", "Отправитель — Архив", "Получатель — Browser Test Branch"):
                        assert value in heading
                    assert "короб" not in heading.lower()
                    assert page.locator("main tbody tr").evaluate_all(
                        "rows => rows.map(row => Array.from(row.cells, cell => cell.textContent))") == expected
                    expect(page.locator("main strong")).to_have_text("Всего карт — 200")
                    metrics = capture(page, out, "archive-issue")
                    assert len(metrics) > 1 and sum(p["rows"] for p in metrics) == 200
                    (out / "pages.json").write_text(json.dumps(metrics))
    assert not errors, errors
    assert not failures, failures[:2]
