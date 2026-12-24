#!/usr/bin/env python3
"""I11-F-02-FIX-01: точечные проверки по замечаниям ревью (R01, R02, R04, R05).

R05/R04: создание карт (QR + вручную), повторный скан — с проверкой текста ответа.
R01: ответственность курьера через shipment_cards/shipment.courier_id и отображение.
R02: исправление размещения — отказ без полномочия, успех с полномочием и резервом.
R04: поиск по ФИО (содержание), отказы (текст), восстановление карты.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import Role, cid, dump, sql, state  # noqa: E402

CHECK = []


def add(sid, role, action, resp, ok, detail=""):
    code = resp.status_code if hasattr(resp, "status_code") else 0
    loc = resp.headers.get("location", "") if hasattr(resp, "headers") else ""
    CHECK.append({"step": sid, "role": role, "action": action, "http": code,
                  "location": loc[:200], "ok": bool(ok), "detail": detail[:400]})
    print(f"[{'OK' if ok else 'FAIL'}] {sid} {role}: {action} -> {code} {detail[:100]}")
    return ok


def text(resp):
    t = re.sub(r"<[^>]+>", " ", resp.text)
    return re.sub(r"\s+", " ", t)


def one(q):
    r = sql(q)
    return r[0] if r else None


def main():
    b, a, co, ad = Role("branch"), Role("archive"), Role("co"), Role("admin")
    courier = one("select id::text from couriers where full_name='Курьер UAT'")[0]
    shelf1 = one("select id::text from archive_shelves where section_name='UAT' and shelf_name='01'")[0]
    shelf2 = one("select id::text from archive_shelves where section_name='UAT' and shelf_name='02'")[0]
    ids = {r[0]: r[1] for r in sql("select username,id::text from users")}

    # ---------------- R05/R04: создание карт и повторный скан ----------------
    r = b.post("/packing/new-box", {"packing_mode": "initial", "service_year": "2026", "command_id": cid()})
    add("R05-box-create", "branch", "POST /packing/new-box initial 2026", r, r.status_code == 303)
    box = one("select id::text from boxes order by created_at desc limit 1")[0]

    r = b.post("/packing/manual-card", {"box_id": box, "card_number": "F02-FIX-MN-1",
                                        "full_name": "Синтетика F02-FIX Ручная", "birth_date": "1987-04-04",
                                        "phone": "", "command_id": cid()})
    ok = add("R05-manual-card", "branch", "POST /packing/manual-card", r, r.status_code == 303)
    card_mn = one("select id::text from cards where card_number='F02-FIX-MN-1'")
    ok &= card_mn is not None

    qr = json.dumps({"version": 1, "card_number": "F02-FIX-QR-1",
                     "full_name": "Синтетика F02-FIX QR", "birth_date": "1986-05-05"})
    r = b.post("/packing/scan-card", {"box_id": box, "qr_payload": qr, "command_id": cid()})
    ok &= add("R05-scan-qr-card", "branch", "POST /packing/scan-card (новая карта)", r, r.status_code == 303)
    card_qr = one("select id::text from cards where card_number='F02-FIX-QR-1'")
    ok &= card_qr is not None

    r = b.post("/packing/scan-card", {"box_id": box, "qr_payload": qr, "command_id": cid()})
    t = text(r)
    dup = ("уже" in t.lower()) or ("находится" in t.lower())
    add("R05-repeat-scan", "branch", "POST /packing/scan-card (повтор той же карты)", r,
        r.status_code == 200 and dup, t[:300])
    rows = sql(f"select count(*) from box_card_memberships where box_id='{box}' and removed_at is null")
    ok &= rows[0][0] == "2"
    add("R05-memberships", "db", "SELECT состав коробки после повтора", r, rows[0][0] == "2",
        f"active memberships={rows[0][0]}")

    # ---------------- R01: ответственность курьера ----------------
    r = b.post("/transfer/drafts", {"box_id": [box], "box_courier": [courier], "command_id": cid()})
    ok &= add("R01-draft", "branch", "POST /transfer/drafts", r, r.status_code == 303)
    ship = one("select id::text from shipments order by created_at desc limit 1")[0]
    r = b.post(f"/transfer/draft/{ship}/handover", {"command_id": cid()})
    ok &= add("R01-handover", "branch", "POST /transfer/draft/{id}/handover", r, r.status_code == 303)

    link = sql(f"""select c.card_number, c.current_location_id is null as loc_null,
                          s.status, cu.full_name
                   from cards c
                   join shipment_cards sc on sc.card_id=c.id and sc.shipment_id='{ship}'
                   join shipments s on s.id=sc.shipment_id
                   join couriers cu on cu.id=s.courier_id
                   where c.id in ('{card_mn[0]}','{card_qr[0]}') order by c.card_number""")
    ok &= add("R01-db-link", "db", "shipment_cards → shipment.courier_id → couriers.full_name", r,
              len(link) == 2 and all(x[3] == "Курьер UAT" and x[1] == "t" for x in link), json.dumps(link, ensure_ascii=False))

    r = b.get(f"/shipments/{ship}")
    t = text(r)
    shown = "Ответственность: Курьер — Курьер UAT" in t
    ok &= add("R01-ui-shipment", "branch", "GET /shipments/{id} (отображение ответственности)", r,
              r.status_code == 200 and shown, "найдено" if shown else t[:300])
    r = a.get(f"/receive?selected_shipment={ship}")
    t = text(r)
    shown2 = "Ответственность: Курьер — Курьер UAT" in t
    ok &= add("R01-ui-receive", "archive", "GET /receive?selected_shipment={id}", r,
              r.status_code == 200 and shown2, "найдено" if shown2 else t[:300])

    r = a.post("/receive/box", {"shipment_id": ship, "box_id": box, "actual_count": "2",
                                "composition_mismatch": "false", "command_id": cid()})
    ok &= add("R01-receive-box", "archive", "POST /receive/box actual_count=2", r, r.status_code == 303)
    st = one(f"select status from shipments where id='{ship}'")[0]
    ok &= st == "received"
    r = a.post("/placement/box", {"box_id": box, "shelf_id": shelf1, "command_id": cid()})
    ok &= add("R02-place-UAT01", "archive", "POST /placement/box UAT/01", r, r.status_code == 303)

    # ---------------- R02: исправление размещения ----------------
    r = co.post("/requests/grouped/create", {"card_ids": [card_qr[0]], "command_id": cid()})
    ok &= add("R02-request-create", "co", "POST /requests/grouped/create", r, r.status_code == 303)
    req = one("select id::text from archive_requests order by created_at desc limit 1")[0]
    r = co.post("/requests/grouped/submit", {"request_id": req, "command_id": cid()})
    ok &= add("R02-request-submit", "co", "POST /requests/grouped/submit", r, r.status_code == 303)
    r = a.post("/requests/archive/grouped/start", {"request_id": req, "command_id": cid()})
    ok &= add("R02-archive-start", "archive", "POST .../grouped/start", r, r.status_code == 303)
    res = one("select count(*) from archive_request_items where reservation_active")
    ok &= res[0] == "1"
    add("R02-reserved", "db", "SELECT reservation_active", r, res[0] == "1", f"reserved={res[0]}")

    r = a.post("/placement/correct-box", {"box_id": box, "shelf_id": shelf2,
                                          "reason_code": "wrong_shelf", "command_id": cid()})
    t = text(r)
    deny_txt = "Нет полномочия на исправление размещения" in t
    ok &= add("R02-correct-denied", "archive", "POST /placement/correct-box без полномочия", r,
              deny_txt, "текст отказа получен" if deny_txt else t[:300])
    shelf_before = one(f"select s.shelf_name from box_placements p join archive_shelves s on s.id=p.shelf_id "
                       f"where p.box_id='{box}' and p.removed_at is null")[0]

    r = ad.post(f"/admin/users/{ids['uat-archive']}/permissions/placement_correct",
                {"enabled": "true", "command_id": cid()})
    ok &= add("R02-grant", "admin", "POST permissions/placement_correct=true", r, r.status_code == 303)
    a.relogin()
    r = a.post("/placement/correct-box", {"box_id": box, "shelf_id": shelf2,
                                          "reason_code": "wrong_shelf", "command_id": cid()})
    ok &= add("R02-correct-allowed", "archive", "POST /placement/correct-box UAT/01→02 с полномочием", r,
              r.status_code == 303 and "Размещение исправлено" in text(r) + r.headers.get("location", ""),
              r.headers.get("location", ""))
    shelf_after = one(f"select s.shelf_name from box_placements p join archive_shelves s on s.id=p.shelf_id "
                      f"where p.box_id='{box}' and p.removed_at is null")[0]
    ok &= shelf_before == "01" and shelf_after == "02"
    add("R02-shelf-change", "db", "SELECT активная полка до/после", r, shelf_before == "01" and shelf_after == "02",
        f"{shelf_before} -> {shelf_after}")
    comp = one(f"select count(*) from box_card_memberships where box_id='{box}' and removed_at is null")[0]
    res2 = one("select count(*) from archive_request_items where request_id=" f"'{req}' and reservation_active")[0]
    ev = one("select count(*) from domain_events where aggregate_type='box' and aggregate_id=" f"'{box}' and event_type='box.placement_corrected'")[0]
    ok &= comp == "2" and res2 == "1" and ev == "1"
    add("R02-invariants", "db", "состав/резерв/событие исправления", r,
        comp == "2" and res2 == "1" and ev == "1",
        f"состав={comp}, резерв={res2}, событий={ev}")

    r = a.post("/requests/archive/grouped/cancel", {"request_id": req, "reason": "Отмена F02-FIX-01 после проверки",
                                                    "command_id": cid()})
    ok &= add("R02-cancel-request", "archive", "POST .../grouped/cancel с причиной", r, r.status_code == 303)
    rq = one(f"select status from archive_requests where id='{req}'")[0]
    res3 = one("select count(*) from archive_request_items where reservation_active")[0]
    ok &= rq == "cancelled" and res3 == "0"
    add("R02-cancel-state", "db", "заявка отменена, резерв снят", r, rq == "cancelled" and res3 == "0",
        f"status={rq}, reserved={res3}")
    r = ad.post(f"/admin/users/{ids['uat-archive']}/permissions/placement_correct",
                {"enabled": "false", "command_id": cid()})
    a.relogin()

    # ---------------- R04: поиск, отказы, восстановление ----------------
    r = b.get("/search?query=Синтетика F02")
    t = text(r)
    ok &= add("R04-search-branch", "branch", "GET /search?query=Синтетика F02", r,
              r.status_code == 200 and "F02-05-MN-1" in t and "F02-01-QR-1" not in t,
              f"своя F02-05-MN-1: {'F02-05-MN-1' in t}; чужая F02-01-QR-1: {'F02-01-QR-1' in t}")
    r = a.get("/search?query=Синтетика F02")
    t = text(r)
    ok &= add("R04-search-archive", "archive", "GET /search?query=Синтетика F02", r,
              r.status_code == 200 and "F02-01-QR-1" in t,
              f"F02-01-QR-1: {'F02-01-QR-1' in t}")
    r = ad.get("/search?query=Синтетика F02")
    t = text(r)
    ok &= add("R04-search-admin", "admin", "GET /search?query=Синтетика F02", r,
              r.status_code == 200 and "F02-01-QR-1" in t and "F02-05-MN-1" in t,
              f"F02-01-QR-1: {'F02-01-QR-1' in t}; F02-05-MN-1: {'F02-05-MN-1' in t}")
    r = b.get("/search?query=F02-01-QR-1")
    t = text(r)
    # номер карты не подменяет поиск по ФИО: карта архива вне scope филиала не показывается
    ok &= add("R04-search-by-number", "branch", "GET /search?query=<номер карты>", r,
              r.status_code == 200 and "F02-01-QR-1" not in t, "номер карты не показан как результат ФИО-поиска")

    r = b.get("/history")
    body = r.text.strip()
    ok &= add("R04-denied-history", "branch", "GET /history без полномочия", r,
              r.status_code == 403 and "Просмотр истории недоступен" in body, body[:200])
    r = b.get("/admin")
    body = text(r)
    ok &= add("R04-denied-admin", "branch", "GET /admin", r,
              r.status_code == 403 and ("403" in body or "недоступ" in body.lower() or "запрещ" in body.lower()),
              body[:160])

    card_co = one("select id::text from cards where card_number='F02-02-MN-1'")[0]
    st = one(f"select status from cards where id='{card_co}'")[0]
    evr = one(f"select string_agg(event_type, ',') from domain_events where aggregate_type='card' and aggregate_id='{card_co}' and event_type in ('card.written_off','card.restored')")[0]
    ok &= st == "active" and "card.written_off" in (evr or "") and "card.restored" in (evr or "")
    add("R04-restore", "db", "карта после восстановления: статус и события", r,
        st == "active" and "card.restored" in (evr or ""), f"status={st}; events={evr}")

    dump("f02-results-5.json", {
        "task": "I11-F-02-FIX-01", "checks": CHECK, "all_ok": all(c["ok"] for c in CHECK),
        "entities": {"box": box, "card_mn": card_mn, "card_qr": card_qr, "shipment": ship,
                     "request": req, "shelf_before": shelf_before, "shelf_after": shelf_after},
        "final_state": state(),
    })
    print("F02-FIX-01:", "PASS" if all(c["ok"] for c in CHECK) else "FAIL")


if __name__ == "__main__":
    main()
