"""Private PG16 cluster for I11. Never attach to a supplied database."""
import contextlib
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from tests.migrations.p00_catalog import require


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(*args, **kwargs):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, **kwargs)


@contextlib.contextmanager
def empty_cluster(*, serializable=False, locks=64):
    require(sys.version_info[:2] == (3, 12) and os.getenv("MEDARCHIVE_ENVIRONMENT") != "production",
            "Use Python 3.12 in a disposable lab")
    require(" 16." in subprocess.check_output(["initdb", "--version"], text=True), "need PG16")
    with tempfile.TemporaryDirectory(prefix="i11-") as directory:
        root = Path(directory)
        data = root / "pg"
        pgport = port()
        passwords = {r: secrets.token_hex(24) for r in ("postgres", "migrator", "runtime", "backup")}
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("MEDARCHIVE_", "PG"))}
        passfile = root / "pgpass"
        passfile.touch(mode=0o600)
        passfile.write_text(f"127.0.0.1:{pgport}:*:postgres:{passwords['postgres']}\n")
        env = dict(clean, PGHOST="127.0.0.1", PGPORT=str(pgport), PGUSER="postgres",
                   PGPASSFILE=str(passfile))
        run("initdb", "-D", data, "-U", "postgres", "-A", "scram-sha-256", "--pwfile=/dev/stdin",
            "--locale=C.UTF-8", "--encoding=UTF8", input=passwords["postgres"]+"\n", text=True, env=clean)
        options = f"-h 127.0.0.1 -p {pgport} -k '' -c dynamic_shared_memory_type=mmap"
        options += f" -c max_locks_per_transaction={int(locks)}"
        if serializable:
            options += " -c default_transaction_isolation=serializable"
        run("pg_ctl", "-D", data, "-l", root/"pg.log", "-o", options, "-w", "start", env=clean)
        try:
            yield root, passwords, env
        finally:
            run("pg_ctl", "-D", data, "-w", "stop", env=clean)


def provision_reference(database, passwords, env, *, revision="head"):
    """Same provisioning sequence as the operator, with synthetic LOGIN passwords."""
    run("createdb", "--template=template0", database, env=env)
    psql = ("psql", "-Xqw", "-d", database, "-v", "ON_ERROR_STOP=1")
    run(*psql, "-f", "db/postgresql/provision-database.sql", env=env)
    run(*psql, input="".join(f"ALTER ROLE medarchive_{r} PASSWORD '{p}';\n"
                             for r, p in passwords.items() if r != "postgres"), text=True, env=env)
    urls = {r: f"postgresql+asyncpg://{'' if r == 'postgres' else 'medarchive_'}{r}:{p}"
               f"@127.0.0.1:{env['PGPORT']}/{database}" for r, p in passwords.items()}
    clean = {k: v for k, v in env.items() if not k.startswith("PG")}
    run(sys.executable, "-m", "alembic", "upgrade", revision,
        env=dict(clean, MEDARCHIVE_MIGRATION_DATABASE_URL=urls["migrator"]))
    run(*psql, "-c", "SET ROLE medarchive_owner", "-f", "db/postgresql/grant-backup-read.sql", env=env)
    return urls


@contextlib.contextmanager
def cluster(*, locks=64):
    with empty_cluster(locks=locks) as (root, passwords, env):
        urls = provision_reference("lab", passwords, env)
        yield root, urls, dict(env, PGDATABASE="lab")
