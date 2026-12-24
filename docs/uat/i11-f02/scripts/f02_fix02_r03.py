#!/usr/bin/env python3
"""I11-F-02-FIX-02: F02-R03 — запрет преждевременного формирования отправления.

Один локальный сценарий на синтетических данных: заявка на 3 карты → обработка →
подтверждена 1 из 3 → попытка draft → отказ по тексту → проверка неизменности →
подтверждение остальных → единое отправление сформировано → отмена, резервов 0.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse as up
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import Role, cid, dump, sql  # noqa: E402

CHECK = []


def add(sid, role, action, resp, ok, detail="", http=None):
    """http — только фактический HTTP-ответ шага; для SQL-проверок None."""
    code = resp.status_code if hasattr(resp, "status_code") else None
    loc = up.unquote(resp.headers.get("location", "")) if hasattr(resp, "headers") else ""
    CHECK.append({"step": sid, "role": role, "action": action,
                  "http": code if http is None else http,
                  "location": loc[:250], "ok": bool(ok), "detail": detail[:400]})
    print(f"[{'OK' if ok else 'FAIL'}] {sid} {role}: -> {code} {detail[:120]}")
    return ok


def text(r):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))


def one(q):
    r = sql(q)
    return r[0] if r else None


def snap(req):
    return {
        "shipments": int(one("select count(*) from shipments")[0]),
        "request_status": one(f"select status from archive_requests where id='{req}'")[0],
        "items": sql(f"select id::text,status,coalesce(reservation_active::text,'') from archive_request_items "
                     f"where request_id='{req}' order by id"),
        "reservations": int(one("select count(*) from archive_request_items where request_id="
                                f"'{req}' and reservation_active")[0]),
        "all_reservations": int(one("select count(*) from archive_request_items where reservation_active")[0]),
    }


def main():
    co, a = Role("co"), Role("archive")
    courier = one("select id::text from couriers where full_name='Курьер UAT'")[0]
    cards = [r[0] for r in sql("select id::text from cards where current_location_id="
                               "(select id from locations where kind='archive' and is_active) "
                               "and status='active' and custody_status='available' "
                               "order by card_number limit 3")]
    assert len(cards) == 3, cards

    r = co.post("/requests/grouped/create", {"card_ids": cards, "command_id": cid()})
    ok = add("R03-create", "co", "POST /requests/grouped/create (3 карты)", r, r.status_code == 303, r.headers.get("location", ""))
    req = one("select id::text from archive_requests order by created_at desc limit 1")[0]
    r = co.post("/requests/grouped/submit", {"request_id": req, "command_id": cid()})
    ok &= add("R03-submit", "co", "POST /requests/grouped/submit", r, r.status_code == 303)
    r = a.post("/requests/archive/grouped/start", {"request_id": req, "command_id": cid()})
    ok &= add("R03-start", "archive", "POST .../grouped/start", r, r.status_code == 303)
    items = sql(f"select id::text from archive_request_items where request_id='{req}' order by id")
    assert len(items) == 3
    first, rest = items[0][0], [x[0] for x in items[1:]]

    r = a.post("/requests/archive/grouped/found", {"request_id": req, "item_ids": [first], "command_id": cid()})
    ok &= add("R03-found-one", "archive", "POST .../grouped/found (1 из 3)", r, r.status_code == 303)
    s_before = snap(req)
    found1 = sum(1 for i in s_before["items"] if i[1] != "pending")
    ok &= found1 == 1 and s_before["reservations"] == 3
    add("R03-state-before", "sql", "состояние до попытки draft (SQL)", None,
        found1 == 1 and s_before["reservations"] == 3, json.dumps(s_before, ensure_ascii=False), http=None)

    # попытка преждевременного формирования с корректными параметрами
    r = a.post("/requests/archive/grouped/draft", {"request_id": req, "courier_id": courier,
                                                   "command_id": cid()})
    loc = up.unquote(r.headers.get("location", ""))
    body = text(r)
    rejected = r.status_code == 303 and ("error=" in r.headers.get("location", "") or "error=" in loc)
    msg = ""
    if rejected:
        m = re.search(r"error=([^&]+)", r.headers.get("location", ""))
        msg = up.unquote(m.group(1)) if m else ""
    ok &= add("R03-draft-premature", "archive", "POST .../grouped/draft (1 из 3 подтверждена)",
              r, rejected, f"отказ: {msg or loc[:200]}")
    s_after = snap(req)
    ok &= add("R03-no-shipment", "sql", "SELECT отправления/состав/резервы после отказа", None,
              s_after["shipments"] == s_before["shipments"] and s_after["request_status"] == "processing"
              and s_after["items"] == s_before["items"] and s_after["reservations"] == 3,
              json.dumps(s_after, ensure_ascii=False), http=None)

    # подтверждение остальных и формирование единого отправления
    r = a.post("/requests/archive/grouped/found", {"request_id": req, "item_ids": rest, "command_id": cid()})
    ok &= add("R03-found-rest", "archive", "POST .../grouped/found (оставшиеся 2)", r, r.status_code == 303)
    allfound = one(f"select count(*) from archive_request_items where request_id='{req}' and status<>'pending'")[0]
    ok &= add("R03-all-found", "sql", "SELECT подтверждено 3 из 3", None, allfound == "3", f"found={allfound}", http=None)

    r = a.post("/requests/archive/grouped/draft", {"request_id": req, "courier_id": courier, "command_id": cid()})
    loc = up.unquote(r.headers.get("location", ""))
    ok &= add("R03-draft-allowed", "archive", "POST .../grouped/draft (3 из 3)", r,
              r.status_code == 303 and "error=" not in loc, loc[:200])
    ship = one(f"select id::text from shipments where request_id='{req}' order by created_at desc limit 1")
    cnt = one(f"select count(*) from shipment_cards where shipment_id='{ship[0]}'")[0] if ship else "0"
    sh_st = one(f"select status from shipments where id='{ship[0]}'")[0] if ship else "-"
    ok &= add("R03-single-shipment", "sql", "SELECT единое отправление draft на 3 карты", None,
              bool(ship) and cnt == "3" and sh_st == "draft",
              f"shipment={ship[0] if ship else None}, cards={cnt}, status={sh_st}", http=None)

    # завершение: отмена заявки, без активных резервов
    r = a.post("/requests/archive/grouped/cancel", {"request_id": req, "reason": "R03 проверка завершена",
                                                    "command_id": cid()})
    loc = up.unquote(r.headers.get("location", ""))
    ok &= add("R03-cancel", "archive", "POST .../grouped/cancel (с причиной)", r,
              r.status_code == 303 and "error=" not in loc, loc[:200])
    rq = one(f"select status from archive_requests where id='{req}'")[0]
    res = one("select count(*) from archive_request_items where reservation_active")[0]
    sh_st2 = one(f"select status from shipments where id='{ship[0]}'")[0] if ship else "-"
    ok &= add("R03-final-no-reservations", "sql", "SELECT заявка/резервы/черновик отправления", None,
              rq == "cancelled" and res == "0", f"request={rq}, reserved={res}, shipment={sh_st2}", http=None)

    dump("f02-results-7.json", {
        "task": "I11-F-02-FIX-02 / F02-R03", "cards": cards, "request": req,
        "checks": CHECK, "all_ok": all(c["ok"] for c in CHECK),
        "final": {"request": rq, "reservation_active": res, "shipment_status": sh_st2},
    })
    print("R03:", "PASS" if all(c["ok"] for c in CHECK) else "FAIL")


if __name__ == "__main__":
    main()
