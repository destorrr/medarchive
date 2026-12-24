"""I11-F-02 — общие помощники сквозной приёмочной проверки на стенде moodle.

Только синтетические данные. Действия пользователей выполняются штатными
HTTP-формами интерфейса (httpx, та же сессия/формы, что у браузера).
Состояние данных читается отдельно, только SELECT под postgres суперпользователем.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from pathlib import Path

import httpx

BASE = "http://192.168.2.92:8085"
STAND = Path("/home/manager/projects/medarchive-i11")
REPO = Path("/home/manager/projects/medarchive-uat")
OUT = REPO / "docs/uat/i11-f02/evidence"

_roles = dict(l.split() for l in (STAND / "i11/etc/site-users.txt").read_text().splitlines() if l.strip())
CREDS = {
    "admin": ("admin", (STAND / "i11/etc/admin.pass").read_text().strip()),
    "branch": ("uat-branch", _roles["uat-branch"]),
    "co": ("uat-co", _roles["uat-co"]),
    "archive": ("uat-archive", _roles["uat-archive"]),
}
_PG_PW = (STAND / "i11/etc/pg-superuser.pass").read_text().strip()


def cid() -> str:
    return str(uuid.uuid4())


def sql(query: str) -> list[list[str]]:
    r = subprocess.run(
        ["docker", "exec", "-e", f"PGPASSWORD={_PG_PW}", "medarchive-i11-db", "psql",
         "-U", "postgres", "-h", "127.0.0.1", "-d", "medarchive", "-AtF", "\t", "-c", query],
        capture_output=True, text=True,
    )
    if r.returncode:
        raise RuntimeError(r.stderr)
    return [l.split("\t") for l in r.stdout.strip("\n").split("\n") if l]


def state() -> dict:
    cards = sql("select card_number,status,custody_status,coalesce(service_year::text,''),"
                "coalesce(current_location_id::text,''),coalesce(external_organization,''),"
                "(select count(*) from box_card_memberships m where m.card_id=c.id and m.removed_at is null) "
                "from cards c order by card_number")
    boxes = sql("select box_number,status,coalesce(service_year::text,''),packing_mode,"
                "coalesce((select l.kind from locations l where l.id=b.current_location_id),''),"
                "(select count(*) from box_card_memberships m where m.box_id=b.id and m.removed_at is null),"
                "coalesce((select s.section_name||'/'||s.shelf_name from box_placements p join archive_shelves s on s.id=p.shelf_id "
                "where p.box_id=b.id and p.removed_at is null),'') from boxes b order by box_number")
    shipments = sql("select shipment_number,status,"
                    "coalesce((select l.kind from locations l where l.id=s.from_location_id),''),"
                    "coalesce((select l.kind from locations l where l.id=s.to_location_id),''),"
                    "coalesce(request_id::text,''),"
                    "(select count(*) from shipment_boxes sb where sb.shipment_id=s.id) "
                    "from shipments s order by shipment_number")
    requests = sql("select request_number,status,"
                   "coalesce((select username from users u where u.id=r.requested_by),''),"
                   "(select count(*) from archive_request_items i where i.request_id=r.id),"
                   "coalesce(fulfillment_shipment_id::text,'') from archive_requests r order by request_number")
    counts = sql("select (select count(*) from domain_events),(select count(*) from command_ledger),"
                 "(select count(*) from archive_request_items),(select count(*) from box_placements),"
                 "(select count(*) from card_placements),(select count(*) from admin_security_audit)")
    return {
        "cards": cards, "boxes": boxes, "shipments": shipments, "requests": requests,
        "counts": counts[0],
    }


class Role:
    def __init__(self, role: str):
        self.role = role
        self.user, self.password = CREDS[role]
        self.c = httpx.Client(base_url=BASE, follow_redirects=False, timeout=30,
                              headers={"Origin": BASE, "Referer": BASE + "/login"})
        r = self.c.post("/login", data={"username": self.user, "password": self.password})
        if r.status_code != 303:
            raise RuntimeError(f"login {role}: {r.status_code}")

    def get(self, path: str):
        return self.c.get(path)

    def post(self, path: str, data: dict):
        return self.c.post(path, data=data)

    def relogin(self):
        self.c = httpx.Client(base_url=BASE, follow_redirects=False, timeout=30,
                              headers={"Origin": BASE, "Referer": BASE})
        r = self.c.post("/login", data={"username": self.user, "password": self.password})
        return r


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(name: str, obj) -> Path:
    p = OUT / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    return p
