"""Real PG16, age, tmpfs mount, two production profiles and recovery."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import asyncpg
import httpx

from medarchive.config import Config
from medarchive.main import create_app
from tests.i11_lab import cluster, run
from tests.i11_operator import fresh_restore
from tests.i11_proxy import proxy_check
from tests.i11_load import dsn, exercise, seed
from tests.migrations.check_p00 import runtime_boundary
from tests.migrations.p00_catalog import require
from tests.test_i11_profiles import profile_check


async def smoke(urls, password, target):
    def url(role):
        return urls[role].rsplit("/", 1)[0] + "/" + target

    conn = await asyncpg.connect(dsn(url("runtime")))
    try:
        await runtime_boundary(conn)
    finally:
        await conn.close()
    conn = await asyncpg.connect(dsn(url("backup")))
    try:
        require(await conn.fetchval("SELECT count(*) FROM cards") > 0, "empty restored cards")
        try:
            await conn.execute("DELETE FROM cards WHERE false")
        except asyncpg.InsufficientPrivilegeError:
            pass
        else:
            raise RuntimeError("backup write")
    finally:
        await conn.close()
    app = create_app(Config(environment="production", cookie_secure=True, transport="https",
                            secret_key=os.urandom(32).hex(), database_url=url("runtime")))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://127.0.0.1"
    ) as client:
        response = await client.post("/login", data={"username": "lab-0", "password": password})
        require(response.status_code == 303 and "session" in client.cookies, "restored login")
        require((await client.get("/packing")).status_code == 200, "restored packing")


def recover(root, urls, env, password, mode, *, operator=False):
    target = "medarchive_restore_" + mode
    folder = root / mode
    key = root / "offline.key"
    clean = {k: v for k, v in env.items() if not k.startswith(("MEDARCHIVE_", "PG"))}
    with tempfile.TemporaryDirectory(dir="/dev/shm") as mount:
        backup = dict(clean, MEDARCHIVE_BACKUP_DIR=str(folder),
                      MEDARCHIVE_BACKUP_DATABASE_URL=urls["backup"],
                      MEDARCHIVE_BACKUP_EXTERNAL_DIR=mount)
        if mode == "age":
            run("age-keygen", "-o", key, stderr=subprocess.DEVNULL)
            backup["MEDARCHIVE_BACKUP_AGE_RECIPIENT"] = subprocess.check_output(
                ["age-keygen", "-y", key], text=True).strip()
        else:
            backup["MEDARCHIVE_BACKUP_MODE"] = "plaintext"
        start = time.monotonic()
        subprocess.run(["scripts/backup.sh"], check=True, env=backup)
        duration = time.monotonic() - start
        archive, = Path(mount).iterdir()
        require(archive.name.endswith(".dump.age" if mode == "age" else ".dump"), "archive type")
        require({p.name for p in folder.iterdir()} == {archive.name, ".backup.lock"}, "temporary files")
        subprocess.run(["scripts/backup.sh", "--status"], env=backup, check=True)
        start = time.monotonic()
        subprocess.run(["scripts/restore.sh", archive, target], check=True,
                       env=dict(env, MEDARCHIVE_RESTORE_IDENTITY=str(key)))
        restored = time.monotonic() - start
        subprocess.run([sys.executable, "-m", "scripts.verify_restore", env["PGDATABASE"], target],
                       env=env, check=True)
        asyncio.run(smoke(urls, password, target))
        result = dict(mode=mode, bytes=archive.stat().st_size, backup_seconds=duration,
                      restore_seconds=restored, restore_with_checks_seconds=time.monotonic()-start)
        if operator:
            fresh_restore(backup, archive, key, password, smoke, env)
        return result


def negative_restore(root, env):
    bad = root / "bad.dump"
    bad.write_bytes(b"not an archive")
    for archive, target in [(bad, "medarchive_restore_bad"),
                            (next((root/"plaintext").glob("*.dump")), "medarchive_restore_plaintext")]:
        result = subprocess.run(["scripts/restore.sh", archive, target], env=env, capture_output=True)
        require(result.returncode != 0, "restore accepted damage or existing target")
    # Change only a throwaway restored copy, after all positive probes. The verifier
    # must catch even a reduction of backup SELECT.
    target = "medarchive_restore_age"
    run("psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", target, "-c",
        "REVOKE SELECT ON public.cards FROM medarchive_backup", env=env)
    failed = subprocess.run([sys.executable, "-m", "scripts.verify_restore", env["PGDATABASE"], target],
                            env=env, capture_output=True, text=True)
    require(failed.returncode != 0 and "backup permissions" in failed.stderr, "ACL drift was missed")


def main():
    with cluster() as (root, urls, env):
        password = asyncio.run(seed(urls, 100, root, env))
        for secure in (True, False):
            asyncio.run(profile_check(urls["runtime"], password, secure))
            asyncio.run(proxy_check(root, urls["runtime"], password, secure))
        asyncio.run(exercise(urls, password, 100, 1))
        for mode in ("plaintext", "age"):
            print(json.dumps(recover(root, urls, env, password, mode, operator=True)))
        negative_restore(root, env)


if __name__ == "__main__":
    main()
