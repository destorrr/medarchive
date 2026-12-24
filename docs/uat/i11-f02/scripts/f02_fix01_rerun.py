#!/usr/bin/env python3
"""I11-F-02-FIX-01: уточнение проверок после разбора (R02/R04/R05).

Сохраняет f02-results-6.json. Не меняет состояние, кроме повторного скана
уже созданной карты в коробке филиала (idempotent-отказ).
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse as up
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import OUT, Role, cid, dump, sql  # noqa: E402

CHECK = []


def add(sid, role, action, resp, ok, detail=""):
    code = resp.status_code if hasattr(resp, "status_code") else 0
    loc = resp.headers.get("location", "") if hasattr(resp, "headers") else ""
    CHECK.append({"step": sid, "role": role, "action": action, "http": code,
                  "location": up.unquote(loc)[:250], "ok": bool(ok), "detail": detail[:400]})
    print(f"[{'OK' if ok else 'FAIL'}] {sid} {role}: -> {code} {detail[:120]}")
    return ok


def text(resp):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", resp.text))


def one(q):
    r = sql(q)
    return r[0] if r else None


def main():
    b, a, ad = Role("branch"), Role("archive"), Role("admin")

    # --- R05: повторный скан (idempotent отказ) ---
    box2 = one("select b.id::text from boxes b join box_card_memberships m on m.box_id=b.id "
               "where m.removed_at is null and m.card_id=(select id from cards where card_number='F02-FIX2-QR-1')")[0]
    qr = json.dumps({"version": 1, "card_number": "F02-FIX2-QR-1",
                     "full_name": "Синтетика F02-FIX2 QR", "birth_date": "1985-07-07"})
    r = b.post("/packing/scan-card", {"box_id": box2, "qr_payload": qr, "command_id": cid()})
    loc = up.unquote(r.headers.get("location", ""))
    ok = add("R05-repeat-scan-fixed", "branch", "POST /packing/scan-card (повтор)", r,
             r.status_code == 303 and "Карта уже находится в этой коробке" in loc, loc[:200])
    mem = one(f"select count(*) from box_card_memberships where card_id=(select id from cards where card_number='F02-FIX2-QR-1') and removed_at is null")[0]
    ok &= add("R05-repeat-no-dup", "db", "состав после повтора: одна активная связь", r, mem == "1", f"memberships={mem}")

    # --- R02: проверка сохранённого результата успешного исправления ---
    res5 = json.loads((OUT / "f02-results-5.json").read_text())
    step = next(c for c in res5["checks"] if c["step"] == "R02-correct-allowed")
    loc5 = up.unquote_plus(step.get("location", ""))
    e = res5["entities"]
    shelf = one(f"select s.shelf_name from box_placements p join archive_shelves s on s.id=p.shelf_id "
                f"where p.box_id='{e['box']}' and p.removed_at is null")[0]
    hist = sql(f"select s.shelf_name from box_placements p join archive_shelves s on s.id=p.shelf_id "
               f"where p.box_id='{e['box']}' order by p.placed_at")
    ev = one(f"select count(*) from domain_events where aggregate_type='box' and aggregate_id='{e['box']}' "
             f"and event_type='box.placement_corrected'")[0]
    comp = one(f"select count(*) from box_card_memberships where box_id='{e['box']}' and removed_at is null")[0]
    ok2 = ("Размещение исправлено" in loc5 and step["http"] == 303 and e["shelf_before"] == "01"
           and e["shelf_after"] == "02" and shelf == "02" and ev == "1" and comp == "2")
    add("R02-saved-success", "evidence", "перепроверка сохранённого 303 и полки 01→02", r, ok2,
        f"HTTP={step['http']}, location={loc5[:80]}, полки={hist}, событие={ev}, состав={comp}")

    # --- R04: поиск по ФИО (содержание, scope) ---
    checks = {
        "branch": ("F02-05-MN-1", "F02-01-QR-1"),
        "archive": ("F02-01-QR-1", "F02-05-MN-1"),
        "admin": ("F02-01-QR-1", "F02-05-MN-1"),
    }
    for role, cl, (must, mustnot) in (("branch", b, checks["branch"]), ("archive", a, checks["archive"]),
                                      ("admin", ad, checks["admin"])):
        r = cl.get("/search?query=" + up.quote("Синтетика"))
        t = text(r)
        ok4 = r.status_code == 200 and must in t and (mustnot not in t if role != "admin" else True)
        ok &= add(f"R04-search-{role}", role, "GET /search?query=Синтетика (содержание)", r, ok4,
                  f"{must}: {must in t}; {mustnot}: {mustnot in t}")

    r = b.get("/search?query=" + up.quote("F02-01-QR-1"))
    t = text(r)
    ok &= add("R04-search-by-number", "branch", "GET /search?query=F02-01-QR-1", r,
              r.status_code == 200 and "ничего не найдено" in t.lower(),
              "номер карты не подменяет поиск по ФИО: «По запросу … ничего не найдено»")

    r = b.get("/admin")
    body = r.text.strip()
    ok &= add("R04-denied-admin", "branch", "GET /admin", r,
              r.status_code == 403 and "Forbidden" in body, body[:160])

    # --- R04: восстановление карты подтверждено ранее (results-5 R04-restore) ---
    r4 = json.loads((OUT / "f02-results-5.json").read_text())
    rst = next(c for c in r4["checks"] if c["step"] == "R04-restore")
    add("R04-restore-ref", "evidence", "ссылка на R04-restore (карта active; card.written_off, card.restored)",
        r, rst["ok"], rst["detail"])

    dump("f02-results-6.json", {"task": "I11-F-02-FIX-01 (уточнение)", "checks": CHECK,
                                "all_ok": all(c["ok"] for c in CHECK)})
    print("FIX-01 rerun:", "PASS" if all(c["ok"] for c in CHECK) else "FAIL")


if __name__ == "__main__":
    main()
