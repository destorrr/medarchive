#!/usr/bin/env python3
"""I11-F-02: F02-06 — корректировка шагов после уточнения предусловий (history_view архиву,
история в своём scope, correct-box с допустимым кодом, внешнее хранение at_court)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from f02_lib import Role, cid, dump, sql, state  # noqa: E402

RESULTS = []


def rec(sc, sid, role, action, resp, expect=None, ok=None, note=""):
    code = resp.status_code if hasattr(resp, "status_code") else 0
    loc = resp.headers.get("location", "") if hasattr(resp, "headers") else ""
    if expect is not None:
        ok = code == expect
    RESULTS.append({"scenario": sc, "step": sid, "role": role, "action": action, "http": code,
                    "location": loc[:200], "ok": bool(ok), "note": note})
    print(f"[{'OK' if ok else 'FAIL'}] {sc} {sid} {role}: {action} -> {code} {loc[:90]}")
    return ok


def one(q):
    r = sql(q)
    return r[0] if r else None


def main():
    sc = "F02-06"
    admin, branch, archive, co = Role("admin"), Role("branch"), Role("archive"), Role("co")
    ids = {r[0]: r[1] for r in sql("select username,id::text from users")}
    card_arch = one("select id::text from cards where card_number='F02-01-QR-1'")[0]
    card_branch = one("select id::text from cards where card_number='F02-05-MN-1'")[0]
    card_co = one("select id::text from cards where card_number='F02-02-MN-1'")[0]

    # --- история архива: без полномочия 403, с полномочием 200 ---
    r = archive.get(f"/history/card/{card_arch}")
    rec(sc, "history-archive-denied", "archive", "GET /history/card/{id} без полномочия", r, expect=403)
    admin.post(f"/admin/users/{ids['uat-archive']}/permissions/history_view",
               {"enabled": "true", "command_id": cid()})
    archive.relogin()
    r = archive.get(f"/history/card/{card_arch}")
    ok = rec(sc, "history-archive-allowed", "archive", "GET /history/card/{id} с полномочием", r, expect=200)

    # --- история филиала: карта в scope филиала ---
    admin.post(f"/admin/users/{ids['uat-branch']}/permissions/history_view",
               {"enabled": "true", "command_id": cid()})
    branch.relogin()
    r = branch.get(f"/history/card/{card_branch}")
    ok &= rec(sc, "history-branch-scope-allowed", "branch", "GET /history/card/{id} (карта филиала)", r, expect=200)
    r = branch.get(f"/history/card/{card_arch}")
    RESULTS.append({"scenario": sc, "step": "history-branch-foreign-scope", "role": "branch",
                    "action": "GET /history/card/{id} чужой карты (вне scope)", "http": r.status_code,
                    "ok": r.status_code == 404,
                    "note": "объектный ACL: карта в архиве, филиалу недоступна"})
    print(f"[{'OK' if r.status_code == 404 else 'FAIL'}] {sc} history-branch-foreign-scope -> {r.status_code}")
    admin.post(f"/admin/users/{ids['uat-branch']}/permissions/history_view",
               {"enabled": "false", "command_id": cid()})
    admin.post(f"/admin/users/{ids['uat-archive']}/permissions/history_view",
               {"enabled": "false", "command_id": cid()})
    branch.relogin(); archive.relogin()

    # --- исправление фактического размещения: право, допустимый код wrong_shelf ---
    box_arch = one("select id::text from boxes where box_number='BX-4'")[0]
    shelf2 = one("select id::text from archive_shelves where section_name='UAT' and shelf_name='02'")[0]
    r = archive.post("/placement/correct-box", {"box_id": box_arch, "shelf_id": shelf2,
        "reason_code": "wrong_shelf", "command_id": cid()})
    RESULTS.append({"scenario": sc, "step": "placement-correct-denied", "role": "archive",
                    "action": "POST /placement/correct-box без полномочия", "http": r.status_code,
                    "ok": r.status_code in (403, 409) or "error=" in r.headers.get("location", "")})
    admin.post(f"/admin/users/{ids['uat-archive']}/permissions/placement_correct",
               {"enabled": "true", "command_id": cid()})
    archive.relogin()
    r = archive.post("/placement/correct-box", {"box_id": box_arch, "shelf_id": shelf2,
        "reason_code": "wrong_shelf", "command_id": cid()})
    ok &= rec(sc, "placement-correct-allowed", "archive", "POST /placement/correct-box UAT/01→02", r, expect=303)
    place = one(f"select string_agg(s.shelf_name,',') from box_placements p join archive_shelves s on s.id=p.shelf_id where p.box_id='{box_arch}' and p.removed_at is null")[0]
    ok &= place == "02"
    admin.post(f"/admin/users/{ids['uat-archive']}/permissions/placement_correct",
               {"enabled": "false", "command_id": cid()})
    archive.relogin()

    # --- внешнее хранение at_court и возврат ---
    r = co.post("/central/custody/mark", {"card_id": card_co, "custody_status": "at_court",
                                         "organization": "Суд UAT", "comment": "F02-06 внешнее хранение",
                                         "command_id": cid()})
    ok &= rec(sc, "custody-mark", "co", "POST /central/custody/mark at_court", r, expect=303)
    cust = one(f"select custody_status||':'||coalesce(external_organization,'') from cards where id='{card_co}'")[0]
    ok &= cust.startswith("at_court")
    r = co.post("/central/custody/return", {"card_id": card_co, "comment": "возврат F02-06",
                                           "command_id": cid()})
    ok &= rec(sc, "custody-return", "co", "POST /central/custody/return", r, expect=303)
    cust2 = one(f"select custody_status from cards where id='{card_co}'")[0]
    ok &= cust2 == "available"

    dump("f02-results-4.json", {"results": RESULTS, "final_state": state(),
          "check": {"placement_after_correct": place, "custody_mark": cust, "custody_after_return": cust2}})
    print("F02-06 дополнение:", "PASS" if all(x["ok"] for x in RESULTS) else "FAIL")


if __name__ == "__main__":
    main()
