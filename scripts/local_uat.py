"""One disposable local PostgreSQL 16 cluster. Never accepts an external DB URL."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from sqlalchemy import select, text

from medarchive.adapters.postgresql.database import Database
from medarchive.adapters.postgresql.models import Location, User
from medarchive.cli import create_first_admin
from medarchive.services.auth_service import AuthService
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_bootstrap import ensure_system_locations
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow

ROOT = Path(__file__).resolve().parents[1]
LOGINS = ("uat-admin", "uat-a", "uat-b", "uat-archive", "uat-co")


async def seed(passwords, runtime):
    await create_first_admin("uat-admin", "Администратор UAT", passwords["uat-admin"])
    os.environ["MEDARCHIVE_DATABASE_URL"] = runtime
    db = Database(runtime)
    try:
        async with db.transaction() as s:
            if await s.scalar(text("SELECT current_user")) != "medarchive_runtime":
                raise RuntimeError("Unexpected identity")
            await ensure_system_locations(s)
            admin = await s.scalar(select(User.id).where(User.username == "uat-admin"))
            service = PostgreSQLAdminService(s)
            auth = AuthService(os.environ["MEDARCHIVE_SECRET_KEY"])
            await service.create_courier(full_name="Курьер UAT", actor_id=admin)
            await service.change_section(actor_id=admin, action="create", name="UAT")
            await service.create_shelf(section_name="UAT", shelf_name="01", actor_id=admin)

            async def user(login, role, branch=None):
                return await service.create_user(
                    username=login, full_name="Тест " + login, role=role, branch_id=branch,
                    password_hash=auth.hash_password(passwords[login]), actor_id=admin)

            await user("uat-archive", "archive")
            await user("uat-co", "central_office")
            flow = PostgreSQLShipmentWorkflow(s)
            intake = PostgreSQLCardIntakeService(s)
            for code in ("A", "B"):
                branch = await service.create_branch(code="UAT-" + code, name="Филиал " + code, actor_id=admin)
                actor = await user("uat-" + code.lower(), "branch", branch.id)
                loc = await s.scalar(select(Location.id).where(Location.branch_id == branch.id))
                for year in ([2024, 2025] if code == "A" else [2024]):
                    box = await flow.create_box(location_id=loc, actor_id=actor.id, service_year=year)
                    for n in range(1, 3 if year == 2024 and code == "A" else 2):
                        payload = json.dumps(dict(version=1, card_number=f"UAT-{n}",
                                                  full_name=f"Пациент Тестовый {n}", birth_date="1980-01-01"))
                        await intake.register_from_qr(actor_id=actor.id, box_id=box.id, payload=payload)
                    print(f"{code} / {year} — {box.box_number}")
    finally:
        await db.close()


def run(check):
    if os.getenv("MEDARCHIVE_ENVIRONMENT") == "production":
        raise RuntimeError("Local UAT only")
    for key in list(os.environ):
        if key.startswith("MEDARCHIVE_"):
            del os.environ[key]
    os.environ.update(MEDARCHIVE_ENVIRONMENT="test", MEDARCHIVE_SECRET_KEY=secrets.token_hex(32))
    root, migrator, app = (secrets.token_hex(24) for _ in range(3))
    container = subprocess.check_output([
        "docker", "run", "--rm", "-d", "-p", "127.0.0.1::5432", "-e", "POSTGRES_PASSWORD",
        "-e", "POSTGRES_DB=medarchive_uat", "postgres:16"
    ], env=dict(os.environ, POSTGRES_PASSWORD=root), text=True).strip()
    try:
        docker = ["docker", "exec", "-i", container]
        for _ in range(60):
            if subprocess.call(docker + ["pg_isready", "-qh", "127.0.0.1", "-U", "postgres",
                                         "-d", "medarchive_uat"]) == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("PostgreSQL startup timeout")
        port = int(subprocess.check_output(["docker", "port", container, "5432/tcp"],
                                           text=True).strip().split(":")[-1])
        subprocess.run(docker + ["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres",
                                 "-d", "medarchive_uat"], check=True, text=True,
                       input=(ROOT / "db/postgresql/bootstrap-principals.sql").read_text() + f"""
            ALTER ROLE medarchive_migrator PASSWORD '{migrator}';
            ALTER ROLE medarchive_runtime PASSWORD '{app}';
            GRANT USAGE, CREATE ON SCHEMA public TO medarchive_owner;
        """)

        def url(role, password):
            return f"postgresql+asyncpg://{role}:{password}@127.0.0.1:{port}/medarchive_uat"

        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True,
                       env=dict(os.environ, MEDARCHIVE_MIGRATION_DATABASE_URL=url("medarchive_migrator", migrator)))
        os.environ["MEDARCHIVE_DATABASE_URL"] = url("postgres", root)
        passwords = {login: "Ua9!" + secrets.token_hex(8) for login in LOGINS}
        asyncio.run(seed(passwords, url("medarchive_runtime", app)))
        if check:
            sys.path.insert(0, str(ROOT))
            from tests.migrations.check_local_uat import verify
            asyncio.run(verify(passwords, docker, url("postgres", root)))
        else:
            import uvicorn
            for login, password in passwords.items():
                print(login, password)
            uvicorn.run("medarchive.main:create_app", factory=True, host="127.0.0.1", port=8086)
    finally:
        subprocess.run(["docker", "stop", container], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Run synthetic smoke and recovery, then exit")
    run(parser.parse_args().check)
