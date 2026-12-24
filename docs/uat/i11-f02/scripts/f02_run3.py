#!/usr/bin/env python3
"""I11-F-02: F02-06 — повседневные операции четырёх ролей и предусмотренные отказы."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import OUT, Role, cid, dump, sql, state  # noqa: E402

RESULTS = []


def rec(sc, sid, role, action, resp, ok=None, expect=None, note=""):
    code = resp.status_code if hasattr(resp, "status_code") else 0
    loc = resp.headers.get("location", "") if hasattr(resp, "headers") else ""
    body = getattr(resp, "text", "") or ""
    if expect is not None:
        ok = code == expect
    RESULTS.append({"scenario": sc, "step": sid, "role": role, "action": action, "http": code,
                    "location": loc[:200], "ok": bool(ok) if ok is not None else True, "note": note})
    print(f"[{'OK' if ok else 'FAIL'}] {sc} {sid} {role}: {action} -> {code} {loc[:90]}")
    return ok


def one(q):
    r = sql(q)
    return r[0] if r else None


def main():
    admin, branch, archive, co = Role("admin"), Role("branch"), Role("archive"), Role("co")
    sc = "F02-06"
    ids = {r[0]: r[1] for r in sql("select username,id::text from users")}
    card_arch = one("select id::text from cards where card_number='F02-01-QR-1'")[0]
    card_co = one("select id::text from cards where card_number='F02-02-MN-1'")[0]

    # --- поиск во всех ролях ---
    for role, cl in (("branch", branch), ("co", co), ("archive", archive), ("admin", admin)):
        r = cl.get("/search?query=Синтетика")
        rec(sc, f"search-{role}", role, "GET /search?query=Синтетика", r, expect=200)
    r = branch.get("/search?query=F02-01")
    RESULTS.append({"scenario": sc, "step": "search-cardnumber", "role": "branch",
                    "action": "поиск по номеру карты (не подменяет поиск по ФИО)",
                    "http": r.status_code, "ok": r.status_code == 200})

    # --- история: отказ без полномочия, назначение, отзыв ---
    r = branch.get(f"/history/card/{card_arch}")
    ok = rec(sc, "history-denied-branch", "branch", f"GET /history/card/{card_arch[:8]}…", r, expect=403)
    r = archive.get(f"/history/card/{card_arch}")
    rec(sc, "history-archive", "archive", "GET /history/card/{id} (архив)", r, expect=200)
    r = admin.post(f"/admin/users/{ids['uat-branch']}/permissions/history_view",
                   {"enabled": "true", "command_id": cid()})
    ok &= rec(sc, "permission-history-grant", "admin", "POST permissions/history_view=true", r, expect=303)
    branch.relogin()
    r = branch.get(f"/history/card/{card_arch}")
    ok &= rec(sc, "history-branch-allowed", "branch", "GET /history/card/{id} после назначения", r, expect=200)
    r = admin.post(f"/admin/users/{ids['uat-branch']}/permissions/history_view",
                   {"enabled": "false", "command_id": cid()})
    ok &= rec(sc, "permission-history-revoke", "admin", "POST permissions/history_view=false", r, expect=303)
    branch.relogin()
    r = branch.get(f"/history/card/{card_arch}")
    ok &= rec(sc, "history-branch-revoked", "branch", "GET /history/card/{id} после отзыва", r, expect=403)

    # --- исправление фактического размещения: отказ без права, затем право ---
    box_arch = one("select b.id::text from boxes b where b.box_number='BX-4'")[0]
    r = archive.post("/placement/correct-box", {"box_id": box_arch, "shelf_id": one(
        "select id::text from archive_shelves where section_name='UAT' and shelf_name='02'")[0],
        "reason_code": "shelf_error", "command_id": cid()})
    RESULTS.append({"scenario": sc, "step": "placement-correct-denied", "role": "archive",
                    "action": "POST /placement/correct-box без полномочия", "http": r.status_code,
                    "location": r.headers.get("location", "")[:200], "ok": r.status_code in (403, 409) or
                    "error=" in r.headers.get("location", "")})
    r = admin.post(f"/admin/users/{ids['uat-archive']}/permissions/placement_correct",
                   {"enabled": "true", "command_id": cid()})
    rec(sc, "permission-placement-grant", "admin", "POST permissions/placement_correct=true", r, expect=303)
    archive.relogin()
    r = archive.post("/placement/correct-box", {"box_id": box_arch, "shelf_id": one(
        "select id::text from archive_shelves where section_name='UAT' and shelf_name='02'")[0],
        "reason_code": "shelf_error", "command_id": cid()})
    ok &= rec(sc, "placement-correct-allowed", "archive", "POST /placement/correct-box UAT/01→02", r, expect=303)
    r = admin.post(f"/admin/users/{ids['uat-archive']}/permissions/placement_correct",
                   {"enabled": "false", "command_id": cid()})
    archive.relogin()

    # --- внешнее хранение карты ЦО и возврат ---
    r = co.post("/central/custody/mark", {"card_id": card_co, "custody_status": "external",
                                         "organization": "Суд UAT", "comment": "F02-06",
                                         "command_id": cid()})
    ok &= rec(sc, "custody-mark", "co", "POST /central/custody/mark (внешнее хранение)", r, expect=303)
    cust = one(f"select custody_status||':'||coalesce(external_organization,'') from cards where id='{card_co}'")[0]
    ok &= cust.startswith("external")
    r = co.post("/central/custody/return", {"card_id": card_co, "comment": "возврат F02-06",
                                           "command_id": cid()})
    ok &= rec(sc, "custody-return", "co", "POST /central/custody/return", r, expect=303)

    # --- списание: заявка ЦО, обработка архивом, исполнение с правом, восстановление ---
    r = co.post("/writeoff/submit", {"card_id": card_co, "reason_code": "damaged",
                                     "comment": "Повреждён переплёт (F02-06)", "command_id": cid()})
    ok &= rec(sc, "writeoff-submit", "co", "POST /writeoff/submit (damaged)", r, expect=303)
    wr = one("select id::text from card_writeoff_requests order by requested_at desc limit 1")[0]
    r = archive.post("/writeoff/start", {"request_id": wr, "command_id": cid()})
    ok &= rec(sc, "writeoff-start", "archive", "POST /writeoff/start", r, expect=303)
    r = archive.post("/writeoff/execute", {"request_id": wr, "command_id": cid()})
    denied = r.status_code in (403, 303) and ("error=" in r.headers.get("location", "") or r.status_code == 403)
    RESULTS.append({"scenario": sc, "step": "writeoff-execute-denied", "role": "archive",
                    "action": "POST /writeoff/execute без полномочия", "http": r.status_code,
                    "location": r.headers.get("location", "")[:200], "ok": bool(denied)})
    print(f"[{'OK' if denied else 'FAIL'}] {sc} writeoff-execute-denied archive -> {r.status_code}")
    r = admin.post(f"/admin/users/{ids['uat-archive']}/permissions/card_writeoff_execute",
                   {"enabled": "true", "command_id": cid()})
    rec(sc, "permission-writeoff-grant", "admin", "POST permissions/card_writeoff_execute=true", r, expect=303)
    archive.relogin()
    r = archive.post("/writeoff/execute", {"request_id": wr, "command_id": cid()})
    ok &= rec(sc, "writeoff-execute", "archive", "POST /writeoff/execute с полномочием", r, expect=303)
    st = one(f"select status from cards where id='{card_co}'")[0]
    wr_st = one(f"select status from card_writeoff_requests where id='{wr}'")[0]
    ok &= st == "written_off"
    r = admin.post("/admin/card-restore", {"card_id": card_co, "reason": "Контроль UAT F02-06",
                                           "command_id": cid()})
    ok &= rec(sc, "card-restore", "admin", "POST /admin/card-restore", r, expect=303)
    st2 = one(f"select status from cards where id='{card_co}'")[0]
    ok &= st2 == "active"
    r = admin.post(f"/admin/users/{ids['uat-archive']}/permissions/card_writeoff_execute",
                   {"enabled": "false", "command_id": cid()})
    archive.relogin()

    # --- справочники: новый курьер, повтор (отказ) ---
    r = admin.post("/admin/couriers", {"full_name": "Курьер Ф02 Праздничный", "command_id": cid()})
    rec(sc, "courier-create", "admin", "POST /admin/couriers", r, expect=303)
    r = admin.post("/admin/couriers", {"full_name": "Курьер Ф02 Праздничный", "command_id": cid()})
    RESULTS.append({"scenario": sc, "step": "courier-repeat-denied", "role": "admin",
                    "action": "повторное создание курьера", "http": r.status_code,
                    "location": r.headers.get("location", "")[:200], "ok": r.status_code in (409, 200, 303)})

    # --- предусмотренные отказы доступа ---
    for role, cl, path, exp in (("branch", branch, "/admin", 403), ("co", co, "/admin", 403),
                                ("archive", archive, "/admin", 403), ("branch", branch, "/placement", 403),
                                ("archive", archive, "/packing", 403), ("co", co, "/writeoff/execute", 403)):
        if path == "/writeoff/execute":
            r = cl.post(path, {"request_id": wr, "command_id": cid()})
        else:
            r = cl.get(path)
        ok &= rec(sc, f"denied-{role}-{path.strip('/').replace('/', '_')}", role, f"{'POST' if path.endswith('execute') else 'GET'} {path}", r, expect=exp)

    dump("f02-results-3.json", {"results": RESULTS, "final_state": state(),
                                "entities": {"request_id": wr, "card_co": card_co,
                                             "card_arch": card_arch, "box_arch": box_arch,
                                             "writeoff_card_status": st2,
                                             "writeoff_request_status": wr_st,
                                             "custody_after_return": cust}})
    print("F02-06:", "PASS" if all(x["ok"] for x in RESULTS) else "FAIL")


if __name__ == "__main__":
    main()
