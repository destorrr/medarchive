#!/usr/bin/env python3
"""I11-F-02: ключевые экраны стенда после сквозных сценариев (8 PNG, 1440x900)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import BASE, CREDS, OUT, sql  # noqa: E402

CHROME = "/home/manager/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome"
VIEW = {"width": 1440, "height": 900}
SHOTS = [
    ("admin", "admin-card-restore", "/admin/card-restore?query=F02-02-MN-1", "восстановление карты"),
    ("admin", "admin-audit", "/admin/audit", "журнал аудита"),
    ("branch", "branch-packing", "/packing", "коробки филиала"),
    ("branch", "branch-requests", "/requests/grouped", "заявки филиала"),
    ("branch", "branch-history-denied", "/history/card/" + sql(
        "select id::text from cards where card_number='F02-01-QR-1'")[0][0], "история без полномочия"),
    ("co", "co-custody", "/central/custody", "реестр карт ЦО"),
    ("archive", "archive-storage", "/storage", "хранение архива"),
    ("archive", "archive-requests", "/requests/archive/grouped?register=completed", "заявки архива (завершённые)"),
]


def main():
    out = OUT / "screens"
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        try:
            for role, name, path, title in SHOTS:
                user, password = CREDS[role]
                ctx = br.new_context(viewport=VIEW)
                page = ctx.new_page()
                page.goto(BASE + "/login")
                page.fill("input[name=username]", user)
                page.fill("input[name=password]", password)
                page.click("button[type=submit]")
                page.wait_for_load_state("networkidle")
                r = page.goto(BASE + path)
                page.wait_for_load_state("networkidle")
                f = out / f"{name}.png"
                page.screenshot(path=str(f), full_page=True)
                data = f.read_bytes()
                entries.append({"role": role, "route": path, "state": title, "file": f"screens/{name}.png",
                                "http": r.status if r else 0, "bytes": len(data),
                                "sha256": hashlib.sha256(data).hexdigest()})
                print(role, name, r.status if r else 0, len(data))
                ctx.close()
        finally:
            br.close()
    (OUT / "screens-index.json").write_text(json.dumps({"base": BASE, "viewport": VIEW, "screens": entries},
                                                       ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
