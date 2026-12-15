"""Disposable PostgreSQL 16 rehearsal. Run from the repository root."""

import asyncio
import json
import os
import secrets
import subprocess as sp
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from uuid import UUID

import asyncpg

ROOT = Path(__file__).resolve().parents[4]
LAB = Path(__file__).resolve().parent
OLD = "b424ca1627d4dddf911738f504adda1017716274"
LOGINS = ["admin", "a", "b", "archive", "co"]


def fresh():
    return "Ua9!" + secrets.token_hex(14)


def report(**data):
    with (OUT / "history.jsonl").open("a") as f:
        print(json.dumps(data, ensure_ascii=False, default=str), file=f)


async def cycle(owner, runtime, pw):
    from medarchive.cli import create_first_admin
    from medarchive.services.auth_service import AuthService
    from tests.migrations.check_p00 import command

    os.environ["MEDARCHIVE_DATABASE_URL"] = owner
    await create_first_admin("uat-admin", "Администратор UAT", pw["admin"])
    db = await asyncpg.connect(owner.replace("+asyncpg", ""))
    rt = await asyncpg.connect(runtime.replace("+asyncpg", ""))
    try:
        assert await rt.fetchval("select current_user") == "medarchive_runtime"
        assert await db.fetchval("select version_num from alembic_version") == "0067_system_units"
        admin = await db.fetchval("select id from users where username='uat-admin'")
        auth = AuthService(os.environ["MEDARCHIVE_SECRET_KEY"])
        await rt.execute("select public.medarchive_ensure_system_locations()")

        async def directory(kind, code, name):
            r = await command(rt, "directory", admin, kind, "create", None, code, name, True)
            return UUID(r["object_id"])

        a = await directory("branch", "UAT-A", "Филиал А")
        b = await directory("branch", "UAT-B", "Филиал Б")
        courier = await directory("courier", "UAT", "Курьер UAT")
        await directory("section", "UAT", "UAT")
        shelf = await directory("shelf", "UAT", "01")
        ids = {}
        for login, role, unit in [
            ("a", "branch", a),
            ("b", "branch", b),
            ("archive", "archive", None),
            ("co", "central_office", None),
        ]:
            obj = await command(
                rt,
                "user_admin",
                admin,
                "create",
                None,
                "uat-" + login,
                "Тест " + login,
                role,
                unit,
                auth.hash_password(pw[login]),
                True,
                False,
            )
            ids[login] = UUID(obj["user_id"])
        sender, ar, co = ids["a"], ids["archive"], ids["co"]
        source = await db.fetchval("select id from locations where branch_id=$1", a)
        target = await db.fetchval("select id from locations where kind='archive'")
        card = UUID(
            (
                await command(
                    rt,
                    "register_card",
                    sender,
                    "HIST-1",
                    "История Тестовая",
                    date(1980, 1, 1),
                    None,
                    "medical_system_qr",
                    False,
                )
            )["card_id"]
        )
        box = UUID((await command(rt, "pack", sender, source, None, [card], "create", False))["box_id"])
        sid = UUID(
            (await command(rt, "shipment_draft", sender, "create", None, source, target, courier, []))[
                "shipment_id"
            ]
        )
        await command(rt, "shipment_draft", sender, "add", sid, None, None, None, [box])
        await command(rt, "shipment_transport", sender, "handover", sid, None)
        await command(rt, "shipment_transport", ar, "receive_box", sid, box)
        await command(rt, "storage", ar, "place", [box], shelf)
        rid = UUID((await command(rt, "grouped_draft", co, "create", None, [card]))["request_id"])
        await command(rt, "grouped_draft", co, "submit", rid, [])
        await command(rt, "grouped_process", ar, "start", rid, None, None, "")
        item = await db.fetchval("select id from archive_request_items where request_id=$1", rid)
        await command(rt, "grouped_process", ar, "remove", rid, item, box, "Сверка")
        await command(rt, "grouped_process", ar, "complete_empty", rid, None, None, "")
        await command(rt, "storage", ar, "place", [box], shelf)
        report(
            revision="0067_system_units",
            closed=await db.fetchval("select count(*) from box_cycles where ended_at is not null"),
            box=box,
        )
        return dict(
            years=[dict(card_id=str(card), service_year=2023)],
            origins=[
                dict(
                    box_id=str(box),
                    location_id=str(source),
                    branch_id=str(a),
                    kind="branch",
                    mode="initial",
                    service_year=2023,
                )
            ],
        )
    finally:
        await rt.close()
        await db.close()


async def current(runtime, owner):
    audit = await asyncpg.connect(owner.replace("+asyncpg", ""))
    rev = await audit.fetchval("select version_num from alembic_version")
    await audit.close()
    from medarchive.adapters.postgresql.database import Database
    from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
    from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
    from medarchive.services.postgresql_shipment_workflow import (
        PostgreSQLShipmentWorkflow,
    )
    from sqlalchemy import text

    db = Database(runtime)
    try:
        async with db.transaction() as s:
            assert await s.scalar(text("select current_user")) == "medarchive_runtime"
            users = dict((await s.execute(text("select username,id from users"))).all())
            report(
                revision=rev,
                closed=await s.scalar(text("select count(*) from box_cycles where ended_at is not null")),
                constraint=await s.scalar(
                    text(
                        "select pg_get_constraintdef(oid) from pg_constraint where conname='ck_target_no_incident_metadata'"
                    )
                ),
            )
            admin = users["uat-admin"]
            service = PostgreSQLAdminService(s)
            await service.create_courier(full_name="Второй Курьер", actor_id=admin)
            await service.create_shelf(section_name="UAT", shelf_name="02", actor_id=admin)
            flow = PostgreSQLShipmentWorkflow(s)
            intake = PostgreSQLCardIntakeService(s)
            for code, year in [("A", 2024), ("A", 2025), ("B", 2024)]:
                loc = await s.scalar(
                    text(
                        "select l.id from locations l join branches b on l.branch_id=b.id where b.code=:code"
                    ),
                    {"code": "UAT-" + code},
                )
                actor = users["uat-" + code.lower()]
                box = await flow.create_box(location_id=loc, actor_id=actor, service_year=year)
                for n in range(1, 4):
                    payload = json.dumps(
                        dict(
                            version=1,
                            card_number=f"P07-{code}-{year}-{n}",
                            full_name=f"Пациент {code} Тестовый {n}",
                            birth_date="1980-01-01",
                        )
                    )
                    await intake.register_from_qr(actor_id=actor, box_id=box.id, payload=payload)
    finally:
        await db.close()


def run(mode):
    if os.getenv("MEDARCHIVE_ENVIRONMENT") == "production" or mode not in ("old", "current"):
        raise RuntimeError("Disposable UAT only")
    for key in list(os.environ):
        if key.startswith("MEDARCHIVE_"):
            del os.environ[key]
    os.environ.update(
        MEDARCHIVE_ENVIRONMENT="test",
        MEDARCHIVE_SECRET_KEY=fresh(),
        MEDARCHIVE_AUTH_BACKEND="postgresql",
        MEDARCHIVE_POSTGRES_ENABLED="true",
    )
    root, migrator, app = fresh(), fresh(), fresh()
    pw = {k: fresh() for k in LOGINS}
    c = sp.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "-p",
            "127.0.0.1::5432",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_DB=medarchive_uat",
            "postgres:16",
        ],
        env=dict(os.environ, POSTGRES_PASSWORD=root),
        text=True,
    ).strip()
    try:
        docker = ["docker", "exec", "-i", c]
        for _ in range(60):
            if (
                sp.call(
                    docker + ["pg_isready", "-qh", "127.0.0.1", "-U", "postgres", "-d", "medarchive_uat"]
                )
                == 0
            ):
                break
            time.sleep(1)
        else:
            raise TimeoutError()
        port = int(sp.check_output(["docker", "port", c, "5432/tcp"], text=True).strip().split(":")[-1])
        sp.run(
            docker + ["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "medarchive_uat"],
            check=True,
            text=True,
            input=(ROOT / "db/postgresql/bootstrap-principals.sql").read_text()
            + f"""
        ALTER ROLE medarchive_migrator PASSWORD '{migrator}';
        ALTER ROLE medarchive_runtime PASSWORD '{app}';
        GRANT USAGE,CREATE ON SCHEMA public TO medarchive_owner;
        """,
        )

        def url(role, password):
            return f"postgresql+asyncpg://{role}:{password}@127.0.0.1:{port}/medarchive_uat"

        owner = url("postgres", root)
        rt = url("medarchive_runtime", app)

        def upgrade(rev, check=True, **extra):
            return sp.run(
                [sys.executable, "-m", "alembic", "upgrade", rev],
                cwd=ROOT,
                env=dict(
                    os.environ,
                    MEDARCHIVE_MIGRATION_DATABASE_URL=url("medarchive_migrator", migrator),
                    **extra,
                ),
                check=check,
                capture_output=not check,
                text=True,
            )

        with tempfile.TemporaryDirectory() as tmp:
            if mode == "old":
                upgrade("0024i_archive_repack")
                tar = sp.check_output(["git", "archive", OLD, "src"], cwd=ROOT)
                sp.run(["tar", "-x", "-C", tmp], input=tar, check=True)
                sp.run(
                    [sys.executable, str(LAB / "incident.py"), str(OUT)],
                    cwd=tmp,
                    env=dict(
                        os.environ,
                        PYTHONPATH=tmp + "/src",
                        MEDARCHIVE_DATABASE_URL=owner,
                        LAB_PASS=pw["admin"],
                    ),
                    check=True,
                )
                block = upgrade("0025_workflow_cutover", False)
                reason = [s for s in block.stderr.splitlines() if "RuntimeError:" in s]
                assert block.returncode and reason, block.stderr[-500:]
                report(revision="0024i_archive_repack", result=reason[-1])
                return
            upgrade("0067_system_units")
            ev = asyncio.run(cycle(owner, rt, pw))
            path = Path(tmp) / "mapping.json"
            path.write_text(json.dumps(ev))
            upgrade("0068_cards_boxes", MEDARCHIVE_0068_EVIDENCE_FILE=str(path))
            upgrade("0069_box_logistics")
            os.environ["MEDARCHIVE_DATABASE_URL"] = rt
            asyncio.run(current(rt, owner))
            import uvicorn

            token = OUT.parent / "session.json"
            with token.open("x") as f:
                json.dump(dict(passwords=pw, container=c), f)
            try:
                uvicorn.run(
                    "medarchive.main:create_app",
                    factory=True,
                    host="127.0.0.1",
                    port=8088 if os.getenv("P07_ZOOM") == "100" else 8086,
                )
            finally:
                token.unlink()
    finally:
        sp.run(["docker", "stop", c], check=True, stdout=sp.DEVNULL)


if __name__ == "__main__":
    os.umask(0o077)
    OUT = Path(sys.argv[2]).resolve()
    OUT.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT))
    run(sys.argv[1])
