#!/usr/bin/env bash
# EF-05: изолированный кластер PG16 (локальные бинарники i11/opt) + reference 0077.
set -Eeuo pipefail
ROOT=/home/manager/projects/medarchive-i11
DR="$ROOT/i11/dr"
PGBIN="$ROOT/i11/opt/usr/lib/postgresql/16/bin"
export LD_LIBRARY_PATH="$ROOT/i11/opt/usr/lib/x86_64-linux-gnu:$ROOT/i11/opt/usr/lib/postgresql/16/lib"
export PATH="$PGBIN:$ROOT/.venv/bin:$PATH"
PORT=55432
umask 077
mkdir -p "$DR"; chmod 700 "$DR"

if [[ ! -f "$DR/pgpass" ]]; then
  python3 - "$DR/pgpass" <<'PY'
import secrets, sys, os
p = sys.argv[1]
fd = os.open(p, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600)
os.write(fd, ("127.0.0.1:55432:*:postgres:" + secrets.token_hex(16) + "\n").encode())
os.close(fd)
PY
fi
export PGPASSFILE="$DR/pgpass"
PGPW=$(cut -d: -f5 "$DR/pgpass")

if [[ ! -f "$DR/pgdata/PG_VERSION" ]]; then
  initdb -D "$DR/pgdata" -U postgres -A scram-sha-256 --pwfile=<(printf '%s\n' "$PGPW") \
    --locale=en_US.utf8 --encoding=UTF8 >/dev/null
fi
if ! pg_isready -h 127.0.0.1 -p $PORT >/dev/null 2>&1; then
  pg_ctl -D "$DR/pgdata" -l "$DR/pg.log" -o "-h 127.0.0.1 -p $PORT -k '' -c max_locks_per_transaction=1024 -c dynamic_shared_memory_type=mmap" -w start >/dev/null
fi
export PGHOST=127.0.0.1 PGPORT=$PORT PGUSER=postgres
psql -XAtw -d postgres -c "select version(), current_setting('server_version_num'), current_setting('server_encoding'), current_setting('max_locks_per_transaction')"
psql -XAtw -d postgres -c "select datcollate, datctype from pg_database where datname='template0'"
if ! psql -XAtw -d postgres -c "select 1 from pg_database where datname='reference'" | grep -q 1; then
  createdb -w --maintenance-db=postgres --template=template0 reference
  psql -Xqw -d reference -v ON_ERROR_STOP=1 -f db/postgresql/provision-database.sql
  python3 - "$DR/roles.json" <<'PY'
import secrets, sys, os, json
p = sys.argv[1]
d = {r: secrets.token_hex(16) for r in ('medarchive_migrator','medarchive_runtime','medarchive_backup','medarchive_owner')}
fd = os.open(p, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600); os.write(fd, json.dumps(d).encode()); os.close(fd)
PY
  python3 - "$DR/roles.json" <<'PY'
import json, sys, subprocess
d = json.load(open(sys.argv[1]))
for r in ('medarchive_migrator','medarchive_runtime','medarchive_backup'):
    sql = f"ALTER ROLE {r} PASSWORD '{d[r]}';"
    subprocess.run(['psql','-Xqw','-d','reference','-v','ON_ERROR_STOP=1','-c',sql], check=True)
PY
  MIG=$(python3 -c "import json;print(json.load(open('$DR/roles.json'))['medarchive_migrator'])")
  MEDARCHIVE_MIGRATION_DATABASE_URL="postgresql+asyncpg://medarchive_migrator:$MIG@127.0.0.1:$PORT/reference" alembic upgrade head
  psql -Xqw -d reference -v ON_ERROR_STOP=1 -c 'SET ROLE medarchive_owner' -f db/postgresql/grant-backup-read.sql
  echo "reference: $(psql -XAtw -d reference -c 'select version_num from public.alembic_version')"
fi
