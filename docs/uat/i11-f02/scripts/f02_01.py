#!/usr/bin/env python3
"""I11-F-02: сквозные маршруты и повседневные операции на стенде moodle.

Запуск:  .venv/bin/python docs/uat/i11-f02/scripts/f02_run.py
Только синтетические данные. Действия — штатные формы/маршруты интерфейса.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import OUT, Role, cid, dump, sql, state  # noqa: E402

RESULTS = []
SHOTS = []


def check(scenario, step, role, action, resp, expected_code, expect_text=None):
    """Записать результат шага. resp — httpx.Response или текст страницы."""
    if hasattr(resp, "status_code"):
        code = resp.status_code
        loc = resp.headers.get("location", "")
        body = resp.text
    else:
        code, loc, body = 0, "", str(resp)
    ok = code == expected_code
    if expect_text and expect_text not in body and expect_text not in loc:
        ok = False
    RESULTS.append({
        "scenario": scenario, "step": step, "role": role, "action": action,
        "http": code, "expected_http": expected_code, "location": loc,
        "ok": ok, "text_check": expect_text,
    })
    print(f"[{'OK' if ok else 'FAIL'}] {scenario} {step} {role} {action} -> {code} {loc[:80]}")
    return ok


def row(sql_text):
    r = sql(sql_text)
    return r[0] if r else None


def main():
    baseline = state()
    dump("f02-baseline-state.json", baseline)

    admin = Role("admin")
    branch = Role("branch")
    archive = Role("archive")
    co = Role("co")

    out = {"results": RESULTS, "scenarios": {}}

    # ---------------- F02-01 Филиал → Архив ----------------
    sc = "F02-01"
    s0 = state()
    r = branch.post("/packing/new-box", {"packing_mode": "initial", "service_year": "2026",
                                         "command_id": cid()})
    ok = check(sc, "01-create-box", "branch", "POST /packing/new-box", r, 303)
    box = row("select id::text from boxes order by created_at desc limit 1")
    box_id = box[0]

    qr = json.dumps({"version": 1, "card_number": "F02-01-QR-1",
                     "full_name": "Синтетика Ф02 Карта QR", "birth_date": "1985-03-12"})
    r = branch.post("/packing/scan-card", {"box_id": box_id, "qr_payload": qr, "command_id": cid()})
    ok &= check(sc, "02-scan-qr-create", "branch", "POST /packing/scan-card (новая карта)", r, 303)

    r = branch.post("/packing/manual-card", {"box_id": box_id, "card_number": "F02-01-MN-1",
                                             "full_name": "Синтетика Ф02 Карта Ручная",
                                             "birth_date": "1979-11-05", "phone": "",
                                             "command_id": cid()})
    ok &= check(sc, "03-manual-create", "branch", "POST /packing/manual-card (новая карта)", r, 303)

    # повторное сканирование той же карты — предусмотренный отказ (дубль в той же коробке)
    r = branch.post("/packing/scan-card", {"box_id": box_id, "qr_payload": qr, "command_id": cid()})
    ok &= check(sc, "04-repeat-scan-denied", "branch", "POST /packing/scan-card (повтор)", r, 200,
                "уже")
    RESULTS[-1]["note"] = "повторное сканирование: коробка та же"

    cards = sql(f"select c.id::text, c.card_number from cards c join box_card_memberships m on m.card_id=c.id "
                f"where m.box_id='{box_id}' and m.removed_at is null order by c.card_number")
    courier = sql("select id::text from couriers where is_active limit 1")[0][0]
    r = branch.post("/transfer/drafts", {"box_id": [box_id], "box_courier": [courier],
                                         "command_id": cid()})
    ok &= check(sc, "05-transfer-draft", "branch", "POST /transfer/drafts", r, 303)
    ship = row("select id::text from shipments where request_id is null order by created_at desc limit 1")
    ship_id = ship[0]
    r = branch.post(f"/transfer/draft/{ship_id}/handover", {"command_id": cid()})
    ok &= check(sc, "06-handover", "branch", f"POST /transfer/draft/{ship_id}/handover", r, 303)
    st = sql(f"select status from shipments where id='{ship_id}'")[0][0]
    ok &= st == "in_transit"
    print("shipment status:", st)

    # Архив: приёмка отправления и размещение коробки
    r = archive.post("/receive/issue", {"shipment_id": ship_id, "actual_count": "2",
                                        "composition_mismatch": "false", "command_id": cid()})
    ok &= check(sc, "07-archive-receive", "archive", "POST /receive/issue (2 карты)", r, 303)
    st = sql(f"select status from shipments where id='{ship_id}'")[0][0]
    print("shipment after receive:", st)
    shelf = sql("select id::text from archive_shelves where section_name='UAT' and shelf_name='01'")[0][0]
    r = archive.post("/placement/box", {"box_id": box_id, "shelf_id": shelf, "command_id": cid()})
    ok &= check(sc, "08-place-box", "archive", "POST /placement/box (UAT / 01)", r, 303)

    s1 = state()
    out["scenarios"][sc] = {
        "ok": bool(ok), "box_id": box_id, "shipment_id": ship_id,
        "cards": cards, "before": s0, "after": s1,
    }
    dump("f02-results.json", out)
    print("F02-01", "PASS" if ok else "FAIL")


if __name__ == "__main__":
    main()
