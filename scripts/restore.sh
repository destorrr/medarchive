#!/usr/bin/env bash
# Isolated DBA session only. Never reuse or drop an existing database.
set -Eeuo pipefail
umask 077
if [[ $# != 2 || ! $2 =~ ^medarchive_restore_[a-z0-9_]{1,40}$ ]]; then
    echo 'Usage: restore.sh ARCHIVE medarchive_restore_SUFFIX' >&2
    exit 2
fi
archive=$1
target=$2
[[ -s $archive && -f $archive && ! -L $archive ]]
[[ $(pg_restore --version) == *" 16."* ]]
[[ $(psql -XAtw -d postgres -v ON_ERROR_STOP=1 -c 'SHOW server_version_num') == 16???? ]]
case "$archive" in
    *.dump.age)
        : "${MEDARCHIVE_RESTORE_IDENTITY:?Offline age identity required}"
        tmp=$(mktemp -d)
        trap 'rm -f -- "$tmp/archive"; rmdir "$tmp"' EXIT
        age -d -i "$MEDARCHIVE_RESTORE_IDENTITY" -o "$tmp/archive" "$archive"
        archive=$tmp/archive
        ;;
    *.dump) ;;
    *) exit 2 ;;
esac
pg_restore --list "$archive" >/dev/null
createdb --no-password --maintenance-db=postgres --template=template0 "$target"
psql -Xqw -d "$target" -v ON_ERROR_STOP=1 -f "$(dirname "$0")/../db/postgresql/provision-database.sql"
pg_restore --no-password --exit-on-error --single-transaction --dbname="$target" "$archive"
[[ $(psql -XAtw -d "$target" -v ON_ERROR_STOP=1 -c 'SELECT version_num FROM public.alembic_version') == 0076_local_consistency ]]
echo 'Archive loaded. Keep isolated until catalog, data, privileges and smoke checks pass.'
