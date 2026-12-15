"""Private child of stand.py. Historical service + read-only browser observations."""

import asyncio
import json
import os
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import uvicorn
from medarchive.adapters.postgresql.database import Database
from medarchive.adapters.postgresql.models import Location, User
from medarchive.cli import create_first_admin
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_bootstrap import ensure_system_locations
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow
from playwright.sync_api import sync_playwright
from sqlalchemy import select, text


async def seed():
    url = os.environ["MEDARCHIVE_DATABASE_URL"]
    parts = urllib.parse.urlsplit(url)
    assert (
        parts.hostname == "127.0.0.1"
        and parts.path == "/medarchive_uat"
        and os.environ["MEDARCHIVE_ENVIRONMENT"] == "test"
    )
    db = Database(url)
    try:
        async with db.transaction() as s:
            assert await s.scalar(text("select version_num from alembic_version")) == "0024i_archive_repack"
        await create_first_admin("uat-admin", "Администратор UAT", os.environ["LAB_PASS"])
        async with db.transaction() as s:
            await ensure_system_locations(s)
            admin = await s.scalar(select(User.id).where(User.username == "uat-admin"))
            d = PostgreSQLAdminService(s)
            c = await d.create_courier(full_name="Курьер Архивный", actor_id=admin)
            b = await d.create_branch(code="HIST", name="Филиал исторический", actor_id=admin)

            def actor(name, role, unit=None):
                return d.create_user(
                    username=name,
                    full_name="Сотрудник " + name,
                    password_hash="!",
                    role=role,
                    branch_id=unit,
                    actor_id=admin,
                )

            sender = await actor("branch", "branch", b.id)
            ar = await actor("archive", "archive")
            src = await s.scalar(select(Location.id).where(Location.branch_id == b.id))
            dest = await s.scalar(select(Location.id).where(Location.kind == "archive"))
            flow = PostgreSQLShipmentWorkflow(s)
            for i in [1, 2]:
                payload = json.dumps(
                    dict(
                        version=1,
                        card_number=f"OLD-{i}",
                        full_name=f"Пациент синтетический {i}",
                        birth_date="1980-01-01",
                    )
                )
                card, _ = await PostgreSQLCardIntakeService(s).register_from_qr(
                    actor_id=sender.id, payload=payload
                )
                box = await flow.create_box(location_id=src, actor_id=sender.id, card_ids=[card.id])
                sh = await flow.create_draft(
                    from_location_id=src, to_location_id=dest, courier_id=c.id, issued_by=sender.id
                )
                await flow.add_box(shipment_id=sh.id, box_id=box.id, actor_id=sender.id)
                await flow.hand_over(shipment_id=sh.id, actor_id=sender.id)
                await flow.register_exception(
                    shipment_id=sh.id,
                    actor_id=ar.id,
                    note="Синтетика. Нарушена упаковка при передаче " + str(i),
                )
                if i == 2:
                    await flow.resolve_exception(
                        shipment_id=sh.id,
                        actor_id=ar.id,
                        resolution_note="Синтетика. Состав сверен с реестром",
                    )
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(seed())
    server = uvicorn.Server(
        uvicorn.Config("medarchive.main:create_app", factory=True, host="127.0.0.1", port=8087)
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    assert server.started
    from capture import Browser

    try:
        with sync_playwright() as pw:
            browser = Browser(
                pw, Path(sys.argv[1]), "http://127.0.0.1:8087", {"admin": os.environ["LAB_PASS"]}
            )
            p = browser.login("admin")
            p.goto(browser.url + "/admin/incidents")
            browser.snap("H01", "Исторические инциденты · 0024i")
            paths = p.locator('a[href^="/admin/incidents/"]').evaluate_all(
                "els=>[...new Set(els.map(e=>e.href))]"
            )
            assert len(paths) == 2
            for n, path in enumerate(paths):
                p.goto(path)
                assert "Синтетика." in p.inner_text("body")
                browser.snap(
                    "H0" + str(n + 2),
                    "Инцидент · 0024i · "
                    + ("разрешён" if "Состав сверен" in p.inner_text("body") else "открыт"),
                )
            browser.close()
    finally:
        server.should_exit = True
        t.join(10)
