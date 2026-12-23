"""Rehearse external failures and the documented DBA procedure on disposable PG16."""
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import asyncpg

from scripts.backup import STAMP, digest
from tests.i11_lab import empty_cluster, provision_reference
from tests.migrations.check_q15 import COMMANDS, HEAD, MARKERS
from tests.migrations.consistency import verify_consistency
from tests.migrations.p00_catalog import catalog, fingerprints, require


# Exercise the real entry point, dump, encryption, mount checks and cleanup.
# Inject only the external write error, after the first bytes have been written.
FAIL_WRITE = """
import errno, runpy, shutil
def fail(src, dst, size):
    dst.write(src.read(128))
    raise OSError(errno.ENOSPC, "simulated full destination")
shutil.copyfileobj = fail
runpy.run_path("scripts/backup.py", run_name="__main__")
"""


def attempt(env, *, error=None):
    local = Path(env["MEDARCHIVE_BACKUP_DIR"])
    before = set(local.glob("medarchive-*"))
    # Do not mistake the fail-closed one-second name collision for a transfer failure.
    while any(datetime.now(UTC).strftime(STAMP) in p.name for p in before):
        time.sleep(.05)
    command = [sys.executable, "-c", FAIL_WRITE] if error == "OSError" else ["scripts/backup.sh"]
    result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=60)
    if error:
        require(result.returncode != 0 and error in result.stderr, f"expected {error}")
    else:
        result.check_returncode()
    created, = set(local.glob("medarchive-*")) - before
    require(created.stat().st_size > 0 and not list(local.glob(".partial-*")), "local publication")
    return created


def outage(backup, archive):
    """Start with exactly one snapshot that already passed a restore and smoke."""
    local = Path(backup["MEDARCHIVE_BACKUP_DIR"])
    remote = archive.parent
    unmounted = local.parent / (local.name + "-bare")
    unmounted.mkdir(mode=0o700)
    expired = (datetime.now(UTC)-timedelta(days=500)).strftime(STAMP)
    first = f"medarchive-{expired}" + "".join(archive.suffixes)
    old = (local/archive.name).rename(local/first)
    external = archive.rename(remote/first)
    checksum = digest(old)

    # No pin or special retention options during failures.
    attempt(dict(backup, MEDARCHIVE_BACKUP_EXTERNAL_DIR=str(unmounted)), error="not mounted")
    require(not list(unmounted.iterdir()) and digest(old) == checksum, "bare path or local loss")
    attempt(backup, error="OSError")
    require(list(remote.iterdir()) == [external] and digest(external) == digest(old) == checksum,
            "failed transfer damaged previous success")

    # A separate empty destination must never be treated as evidence
    # that the old local copy is redundant.
    env = dict(backup, MEDARCHIVE_BACKUP_RESTORED=old.name)
    with tempfile.TemporaryDirectory(dir=remote.parent) as empty:
        changed = dict(backup, MEDARCHIVE_BACKUP_EXTERNAL_DIR=empty)
        attempt(changed, error="OSError")
        require(not list(Path(empty).iterdir()) and digest(old) == checksum, "failure on empty storage")
        retry = attempt(dict(env, MEDARCHIVE_BACKUP_EXTERNAL_DIR=empty))
        require(digest(Path(empty)/retry.name) == digest(retry) and digest(old) == checksum, "retry")

    # D19: keep the exact last restore-tested name through multiple successful runs.
    attempt(env)
    final = attempt(env)
    require(digest(remote/final.name) == digest(final) and digest(old) == digest(external) == checksum,
            "restore-tested snapshot expired")
    require(not list(remote.glob(".partial-*")), "incomplete external file")
    print(f"{local.name}: 500 days, missing mount, partial write, empty mount, retry and D19 retention OK")
    return external, remote/final.name


async def snapshot(env, database):
    conn = await asyncpg.connect(host=env["PGHOST"], port=int(env["PGPORT"]), user=env["PGUSER"],
                                 passfile=env["PGPASSFILE"], database=database,
                                 server_settings={"timezone": "UTC"})
    try:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            require(await conn.fetchval("SELECT version_num FROM public.alembic_version") == HEAD, "revision")
            await verify_consistency(conn)
            cat = await catalog(conn, commands=COMMANDS, patches=MARKERS)
            return cat, await fingerprints(conn, cat)
    finally:
        await conn.close()


def fresh_restore(backup, archive, key, password, smoke, source_env):
    source = asyncio.run(snapshot(source_env, source_env["PGDATABASE"]))
    prior, latest = outage(backup, archive)
    with empty_cluster() as (_, passwords, env):
        require("PGPASSWORD" not in env and "PGDATABASE" not in env, "unexpected DBA overrides")
        check = ["psql", "-XAtw", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c"]
        require(subprocess.check_output(check + [
            "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'medarchive_%'"], env=env).strip() == b"0",
            "expected a pristine cluster")
        restore = dict(env, MEDARCHIVE_RESTORE_IDENTITY=str(key)) if latest.suffix == ".age" else env
        target = "medarchive_restore_dr"
        subprocess.run(["scripts/restore.sh", latest, target], env=restore, check=True)
        require(subprocess.check_output(check + [
            "SELECT count(*) FROM pg_roles WHERE rolname IN ('medarchive_owner','medarchive_migrator',"
            "'medarchive_runtime','medarchive_backup')"], env=env).strip() == b"4", "missing principals")

        # Before any second bootstrap or password assignment, compare directly
        # across clusters. Re-provisioning must not mask a missing membership.
        restored = asyncio.run(snapshot(env, target))
        require(restored == source and len(restored[1]) == 33, "pristine restore differs from source")
        print("Before reference provisioning: exact source catalog, roles, ACL and 33 fingerprints OK")

        # Compare against a separately migrated reference, then an exact copy of
        # the known-good snapshot. No commands have changed the idle source.
        urls = provision_reference("reference", passwords, env)
        verify = [sys.executable, "-m", "scripts.verify_restore"]
        subprocess.run(verify + ["reference", target, "--schema-only"], env=env, check=True)
        subprocess.run(["scripts/restore.sh", prior, "medarchive_restore_prior"], env=restore, check=True)
        subprocess.run(verify + ["medarchive_restore_prior", target], env=env, check=True)
        asyncio.run(smoke(urls, password, target))
        print(f"{latest.suffix}: clean PG16, pgpass, bootstrap, independent reference, data and smoke OK")
