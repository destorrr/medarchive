#!/usr/bin/env python3
"""I11-F-02 — продолжение: приёмка коробок получателем (/receive/box), маршруты F02-03..F02-05.

Запуск после f02_run.py (отправления F02-01/F02-02 уже в пути).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import OUT, Role, cid, dump, sql, state  # noqa: E402

RESULTS, SCEN = [], {}


def step(sc, sid, role, action, resp, expect=303, text=None, note=""):
    code = resp.status_code if hasattr(resp, "status_code") else 0
    loc = resp.headers.get("location", "") if hasattr(resp, "headers") else ""
    body = getattr(resp, "text", "") or ""
    ok = code == expect
    if text and text not in body and text not in loc:
        ok = False
    RESULTS.append({"scenario": sc, "step": sid, "role": role, "action": action,
                    "http": code, "expected": expect, "location": loc[:200],
                    "ok": bool(ok), "note": note})
    print(f"[{'OK' if ok else 'FAIL'}] {sc} {sid} {role}: {action} -> {code} {loc[:110]}")
    return ok


def one(q):
    r = sql(q)
    return r[0] if r else None


def main():
    admin, branch, archive, co = Role("admin"), Role("branch"), Role("archive"), Role("co")
    loc = {k: one(f"select id::text from locations where kind='{k}' and is_active")[0]
           for k in ("branch", "archive", "central_office")}
    courier = one("select id::text from couriers where is_active order by full_name limit 1")[0]
    shelf1 = one("select id::text from archive_shelves where section_name='UAT' and shelf_name='01'")[0]
    shelf2 = one("select id::text from archive_shelves where section_name='UAT' and shelf_name='02'")[0]

    # ---------- F02-01: приёмка коробки архивом и размещение ----------
    sc = "F02-01"
    ship1 = one("select id::text from shipments where shipment_number=1")[0]
    box1 = one(f"select box_id::text from shipment_boxes where shipment_id='{ship1}'")[0]
    st = one(f"select status from shipments where id='{ship1}'")[0]
    if st != "received":
        r = archive.post("/receive/box", {"shipment_id": ship1, "box_id": box1, "actual_count": "2",
                                          "composition_mismatch": "false", "command_id": cid()})
        ok = step(sc, "07-archive-receive-box", "archive", "POST /receive/box actual_count=2", r, 303)
        st = one(f"select status from shipments where id='{ship1}'")[0]
    else:
        ok = True
        RESULTS.append({"scenario": sc, "step": "07-archive-receive-box", "role": "archive",
                        "action": "POST /receive/box actual_count=2", "http": 303, "ok": True,
                        "note": "выполнено в предыдущем запуске"})
    if not sql(f"select 1 from box_placements where box_id='{box1}' and removed_at is null"):
        r = archive.post("/placement/box", {"box_id": box1, "shelf_id": shelf1, "command_id": cid()})
        ok &= step(sc, "08-place-box", "archive", "POST /placement/box UAT/01", r, 303)
    cards1 = sql(f"select c.card_number,c.status,c.custody_status from cards c join box_card_memberships m "
                 f"on m.card_id=c.id where m.box_id='{box1}' and m.removed_at is null")
    place = sql(f"select s.section_name||'/'||s.shelf_name from box_placements p join archive_shelves s on s.id=p.shelf_id where p.box_id='{box1}' and p.removed_at is null")
    # фиксация отказов: повторная приёмка уже принятой коробки
    r2 = archive.post("/receive/box", {"shipment_id": ship1, "box_id": box1, "actual_count": "2",
                                       "composition_mismatch": "false", "command_id": cid()})
    RESULTS.append({"scenario": sc, "step": "09-repeat-receive-denied", "role": "archive",
                    "action": "повторная приёмка принятой коробки", "http": r2.status_code,
                    "location": r2.headers.get("location", "")[:200],
                    "ok": ("error=" in r2.headers.get("location", "")) or r2.status_code in (200, 404, 409, 422)})
    SCEN[sc] = {"ok": bool(ok) and st == "received" and bool(place), "shipment": ship1, "box": box1,
                "final": {"shipment": st, "placement": place, "cards": cards1}}

    # ---------- F02-02: приёмка смешанной коробки в ЦО ----------
    sc = "F02-02"
    ship2 = one("select id::text from shipments where shipment_number=2")[0]
    mixed1 = one(f"select box_id::text from shipment_boxes where shipment_id='{ship2}'")[0]
    r = co.post("/receive/box", {"shipment_id": ship2, "box_id": mixed1, "actual_count": "1",
                                 "composition_mismatch": "false", "command_id": cid()})
    ok = step(sc, "08-co-receive-box", "co", "POST /receive/box actual_count=1", r, 303)
    st = one(f"select status from shipments where id='{ship2}'")[0]
    card2 = one("select id::text from cards where card_number='F02-02-MN-1'")[0]
    card_loc = one(f"select l.kind from cards c join locations l on l.id=c.current_location_id where c.id='{card2}'")[0]
    box_st = one(f"select status from boxes where id='{mixed1}'")[0]
    ok &= st == "received" and card_loc == "central_office"
    SCEN[sc] = {"ok": bool(ok), "shipment": ship2, "mixed_box": mixed1, "card": card2,
                "final": {"shipment": st, "card_loc": card_loc, "mixed_box_status": box_st}}

    # ---------- F02-03: ЦО → Архив ----------
    sc = "F02-03"
    r = co.post("/central/packing/new-box", {"command_id": cid()})
    ok = step(sc, "01-co-box", "co", "POST /central/packing/new-box", r, 303)
    cobox1 = one("select id::text from boxes order by created_at desc limit 1")[0]
    r = co.post("/central/packing/add-card", {"box_id": cobox1, "card_id": card2, "command_id": cid()})
    ok &= step(sc, "02-add-card", "co", "POST /central/packing/add-card", r, 303)
    r = co.post("/central/transfer/draft", {"box_id": [cobox1], "to_location_id": loc["archive"],
                                            "courier_id": courier, "command_id": cid()})
    ok &= step(sc, "03-draft-to-archive", "co", "POST /central/transfer/draft (→ Архив)", r, 303)
    ship3 = one("select id::text from shipments order by created_at desc limit 1")[0]
    r = co.post(f"/central/transfer/draft/{ship3}/handover", {"command_id": cid()})
    ok &= step(sc, "04-handover", "co", "POST /central/transfer/draft/{id}/handover", r, 303)
    r = archive.post("/receive/box", {"shipment_id": ship3, "box_id": cobox1, "actual_count": "1",
                                      "composition_mismatch": "false", "command_id": cid()})
    ok &= step(sc, "05-archive-receive", "archive", "POST /receive/box actual_count=1", r, 303)
    r = archive.post("/placement/box", {"box_id": cobox1, "shelf_id": shelf2, "command_id": cid()})
    ok &= step(sc, "06-place-box", "archive", "POST /placement/box UAT/02", r, 303)
    st = one(f"select status from shipments where id='{ship3}'")[0]
    card_loc = one(f"select l.kind from cards c join locations l on l.id=c.current_location_id where c.id='{card2}'")[0]
    ok &= st == "received" and card_loc == "archive"
    SCEN[sc] = {"ok": bool(ok), "co_box": cobox1, "shipment": ship3, "card": card2,
                "final": {"shipment": st, "card_loc": card_loc}}

    # ---------- F02-04: Архив → ЦО ----------
    sc = "F02-04"
    r = co.post("/requests/grouped/create", {"card_ids": [card2], "command_id": cid()})
    ok = step(sc, "01-co-request-create", "co", "POST /requests/grouped/create", r, 303)
    req_id = one("select id::text from archive_requests order by created_at desc limit 1")[0]
    r = co.post("/requests/grouped/submit", {"request_id": req_id, "command_id": cid()})
    ok &= step(sc, "02-co-request-submit", "co", "POST /requests/grouped/submit", r, 303)
    r = archive.post("/requests/archive/grouped/start", {"request_id": req_id, "command_id": cid()})
    ok &= step(sc, "03-archive-start", "archive", "POST .../grouped/start", r, 303)
    item = one(f"select id::text from archive_request_items where request_id='{req_id}'")[0]
    r = archive.post("/requests/archive/grouped/found", {"request_id": req_id, "item_ids": [item],
                                                         "command_id": cid()})
    ok &= step(sc, "04-archive-found", "archive", "POST .../grouped/found (item_ids)", r, 303)
    r = archive.post("/requests/archive/grouped/draft", {"request_id": req_id, "courier_id": courier,
                                                         "command_id": cid()})
    ok &= step(sc, "05-archive-draft", "archive", "POST .../grouped/draft (курьер)", r, 303)
    ship4 = one(f"select id::text from shipments where request_id='{req_id}' order by created_at desc limit 1")[0]
    r = archive.post("/requests/archive/grouped/handover", {"request_id": req_id, "shipment_id": ship4,
                                                            "command_id": cid()})
    ok &= step(sc, "06-archive-handover", "archive", "POST .../grouped/handover", r, 303)
    r = co.post("/receive/issue", {"shipment_id": ship4, "actual_count": "1",
                                   "composition_mismatch": "false", "command_id": cid()})
    ok &= step(sc, "07-co-receive", "co", "POST /receive/issue actual_count=1", r, 303)
    st = one(f"select status from shipments where id='{ship4}'")[0]
    rq = one(f"select status from archive_requests where id='{req_id}'")[0]
    card_loc = one(f"select l.kind from cards c join locations l on l.id=c.current_location_id where c.id='{card2}'")[0]
    ok &= st == "received" and rq == "completed" and card_loc == "central_office"
    SCEN[sc] = {"ok": bool(ok), "request": req_id, "shipment": ship4, "card": card2,
                "final": {"shipment": st, "request": rq, "card_loc": card_loc}}

    # ---------- F02-05: Архив → Филиал ----------
    sc = "F02-05"
    r = branch.post("/packing/new-box", {"packing_mode": "initial", "service_year": "2026", "command_id": cid()})
    ok = step(sc, "00-box", "branch", "POST /packing/new-box (initial 2026)", r, 303)
    tmpbox = one("select id::text from boxes order by created_at desc limit 1")[0]
    r = branch.post("/packing/manual-card", {"box_id": tmpbox, "card_number": "F02-05-MN-1",
                                             "full_name": "Синтетика Ф02 Возврат", "birth_date": "1988-02-02",
                                             "phone": "", "command_id": cid()})
    ok &= step(sc, "01-manual-card", "branch", "POST /packing/manual-card", r, 303)
    card5 = one("select id::text from cards where card_number='F02-05-MN-1'")[0]
    r = branch.post("/transfer/drafts", {"box_id": [tmpbox], "box_courier": [courier], "command_id": cid()})
    ok &= step(sc, "02-to-archive-draft", "branch", "POST /transfer/drafts (→ Архив)", r, 303)
    ship5a = one("select id::text from shipments order by created_at desc limit 1")[0]
    r = branch.post(f"/transfer/draft/{ship5a}/handover", {"command_id": cid()})
    ok &= step(sc, "03-handover", "branch", "POST /transfer/draft/{id}/handover", r, 303)
    r = archive.post("/receive/box", {"shipment_id": ship5a, "box_id": tmpbox, "actual_count": "1",
                                      "composition_mismatch": "false", "command_id": cid()})
    ok &= step(sc, "04-archive-receive", "archive", "POST /receive/box actual_count=1", r, 303)
    r = archive.post("/placement/box", {"box_id": tmpbox, "shelf_id": shelf1, "command_id": cid()})
    ok &= step(sc, "05-place-box", "archive", "POST /placement/box UAT/01", r, 303)

    r = branch.post("/requests/grouped/create", {"card_ids": [card5], "command_id": cid()})
    ok &= step(sc, "06-branch-request", "branch", "POST /requests/grouped/create", r, 303)
    req5 = one("select id::text from archive_requests order by created_at desc limit 1")[0]
    r = branch.post("/requests/grouped/submit", {"request_id": req5, "command_id": cid()})
    ok &= step(sc, "07-branch-submit", "branch", "POST /requests/grouped/submit", r, 303)
    r = archive.post("/requests/archive/grouped/start", {"request_id": req5, "command_id": cid()})
    ok &= step(sc, "08-archive-start", "archive", "POST .../grouped/start", r, 303)
    item5 = one(f"select id::text from archive_request_items where request_id='{req5}'")[0]
    r = archive.post("/requests/archive/grouped/found", {"request_id": req5, "item_ids": [item5],
                                                         "command_id": cid()})
    ok &= step(sc, "09-archive-found", "archive", "POST .../grouped/found", r, 303)
    r = archive.post("/requests/archive/grouped/draft", {"request_id": req5, "courier_id": courier,
                                                         "command_id": cid()})
    ok &= step(sc, "10-archive-draft", "archive", "POST .../grouped/draft", r, 303)
    ship5 = one(f"select id::text from shipments where request_id='{req5}' order by created_at desc limit 1")[0]
    r = archive.post("/requests/archive/grouped/handover", {"request_id": req5, "shipment_id": ship5,
                                                            "command_id": cid()})
    ok &= step(sc, "11-archive-handover", "archive", "POST .../grouped/handover", r, 303)
    r = branch.post("/receive/issue", {"shipment_id": ship5, "actual_count": "1",
                                       "composition_mismatch": "false", "command_id": cid()})
    ok &= step(sc, "12-branch-receive", "branch", "POST /receive/issue actual_count=1", r, 303)
    st = one(f"select status from shipments where id='{ship5}'")[0]
    rq = one(f"select status from archive_requests where id='{req5}'")[0]
    card_loc = one(f"select l.kind from cards c join locations l on l.id=c.current_location_id where c.id='{card5}'")[0]
    ok &= st == "received" and rq == "completed" and card_loc == "branch"
    SCEN[sc] = {"ok": bool(ok), "request": req5, "shipment": ship5, "card": card5,
                "final": {"shipment": st, "request": rq, "card_loc": card_loc}}

    dump("f02-results-2.json", {"results": RESULTS, "scenarios": SCEN, "state": state()})
    print(json.dumps({k: v["ok"] for k, v in SCEN.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
